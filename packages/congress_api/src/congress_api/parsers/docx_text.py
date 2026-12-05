"""Read native main-body text from a bounded WordprocessingML package."""
import re
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED
from zlib import error as ZlibError

from lxml import etree

from congress_shared.zip_archive import ArchiveReadError, ZipLimits, open_zip_archive, read_zip_member_prefix


ZIP_LIMITS = ZipLimits()
MAX_METADATA_BYTES = 256 << 10
MAX_MAIN_XML_BYTES = 8 << 20
MAX_TEXT_BYTES = 8 << 20

PACKAGE_RELATIONSHIPS = '{http://schemas.openxmlformats.org/package/2006/relationships}'
PACKAGE_CONTENT_TYPES = '{http://schemas.openxmlformats.org/package/2006/content-types}'
WORD_NAMESPACES = (
    '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}',
    '{http://purl.oclc.org/ooxml/wordprocessingml/main}',
)
DOCUMENT_RELATIONSHIPS = {
    'http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument',
    'http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument',
}
DOCUMENT_CONTENT_TYPE = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml'
COMPATIBILITY_CHOICE = '{http://schemas.openxmlformats.org/markup-compatibility/2006}Choice'


class DocxRefusal(ValueError):
    """A stable source-reading outcome with no published text."""


def _xml_member(archive, name, limit, *, missing='unsupported_docx_package'):
    members = [entry for entry in archive.infolist() if entry.orig_filename == name]
    if not members:
        raise DocxRefusal(missing)
    if len(members) != 1 or members[0].is_dir():
        raise DocxRefusal('docx_ambiguous_member')
    entry = members[0]
    if entry.flag_bits & 1 or entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
        raise DocxRefusal('docx_unsupported_member')
    if entry.file_size > limit:
        raise DocxRefusal('docx_member_size_limit')
    try:
        data = read_zip_member_prefix(archive, entry, byte_limit=limit + 1)
    except (BadZipFile, EOFError, OSError, ValueError, RuntimeError, NotImplementedError, ZlibError):
        raise DocxRefusal('docx_corrupt_member') from None
    if len(data) != entry.file_size:
        raise DocxRefusal('docx_corrupt_member')
    try:
        parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)
        root = etree.fromstring(data, parser)
    except (etree.XMLSyntaxError, LookupError, ValueError):
        raise DocxRefusal('docx_invalid_xml') from None
    if root.getroottree().docinfo.doctype:
        raise DocxRefusal('docx_disallowed_doctype')
    return root


def _part_path(target):
    try:
        uri = urlsplit(target)
        path = uri.path.removeprefix('/')
        decoded = unquote(path, errors='strict')
    except ValueError:
        raise DocxRefusal('docx_invalid_main_relationship') from None
    if (uri.scheme or uri.netloc or uri.query or uri.fragment or '\\' in decoded
            or re.search(r'[\x00-\x20\x7f]|%(?![0-9a-f]{2})|%2f', target, re.IGNORECASE)
            or any(segment in {'', '.', '..'} for segment in decoded.split('/'))
            or any(ord(char) < 32 for char in decoded)):
        raise DocxRefusal('docx_invalid_main_relationship')
    # OPC keeps percent escapes in the ZIP item name.
    return path


def _document_part(archive):
    types = _xml_member(archive, '[Content_Types].xml', MAX_METADATA_BYTES)
    relationships = _xml_member(archive, '_rels/.rels', MAX_METADATA_BYTES)
    if (types.tag != PACKAGE_CONTENT_TYPES + 'Types'
            or relationships.tag != PACKAGE_RELATIONSHIPS + 'Relationships'):
        raise DocxRefusal('unsupported_docx_package')
    main = [rel for rel in relationships.iterchildren(PACKAGE_RELATIONSHIPS + 'Relationship')
            if rel.get('Type') in DOCUMENT_RELATIONSHIPS]
    if not main:
        raise DocxRefusal('unsupported_docx_package')
    if len(main) != 1 or main[0].get('TargetMode', 'Internal') != 'Internal':
        raise DocxRefusal('docx_invalid_main_relationship')
    path = _part_path(main[0].get('Target', ''))
    overrides = [part.get('ContentType') for part in types.iterchildren(PACKAGE_CONTENT_TYPES + 'Override')
                 if part.get('PartName') == '/' + path]
    extension = path.rsplit('.', 1)[-1].lower()
    content_types = overrides or [
        part.get('ContentType') for part in types.iterchildren(PACKAGE_CONTENT_TYPES + 'Default')
        if part.get('Extension', '').lower() == extension
    ]
    if content_types != [DOCUMENT_CONTENT_TYPE]:
        raise DocxRefusal('unsupported_docx_package')
    return _xml_member(archive, path, MAX_MAIN_XML_BYTES, missing='docx_missing_main_part')


def _main_text(document, word):
    bodies = document.findall(word + 'body')
    if len(bodies) != 1:
        raise DocxRefusal('docx_invalid_main_body')
    skip = {word + name for name in ('del', 'moveFrom', 'drawing', 'pict', 'object', 'txbxContent')}
    skip.add(COMPATIBILITY_CHOICE)
    breaks = {word + 'tab': '\t', word + 'ptab': '\t', word + 'br': '\n', word + 'cr': '\n',
              word + 'noBreakHyphen': '\u2011'}
    paragraphs, fragments = [], []
    inside_paragraph = False
    walk = etree.iterwalk(bodies[0], events=('start', 'end'))
    for event, element in walk:
        tag = element.tag
        if event == 'start':
            if tag in skip:
                walk.skip_subtree()
            elif tag == word + 'altChunk':
                raise DocxRefusal('docx_unsupported_linked_content')
            elif tag == word + 'p':
                if inside_paragraph:
                    raise DocxRefusal('docx_invalid_main_body')
                inside_paragraph = True
        elif tag == word + 'p':
            paragraph = ''.join(fragments).strip()
            if paragraph:
                paragraphs.append(paragraph)
            fragments.clear()
            inside_paragraph = False
        elif inside_paragraph:
            if tag == word + 't':
                fragments.append(element.text or '')
            elif tag in breaks:
                fragments.append(breaks[tag])
    text = '\n'.join(paragraphs)
    if not text:
        raise DocxRefusal('docx_empty_main_text')
    if len(text.encode()) > MAX_TEXT_BYTES:
        raise DocxRefusal('docx_text_size_limit')
    return text


def extract(data):
    """Return unpaginated text from the declared main part without loading other content."""
    if not data.startswith(b'PK\x03\x04'):
        raise DocxRefusal('unsupported_docx_package')
    try:
        with open_zip_archive(data, limits=ZIP_LIMITS) as archive:
            document = _document_part(archive)
    except ArchiveReadError as exc:
        raise DocxRefusal('docx_' + exc.status) from None
    for word in WORD_NAMESPACES:
        if document.tag == word + 'document':
            return _main_text(document, word)
    raise DocxRefusal('unsupported_docx_package')
