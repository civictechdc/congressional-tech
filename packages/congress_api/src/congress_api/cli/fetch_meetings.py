"""Capture meetings through the shared raw Fetcher, ReceiptWriter and BodyStore.

A JSON spec can include house_xml_targets, a list of reviewed event_id and url
pairs. These targets fetch only the named meeting XML, with no page discovery
or witness-list requests.

`--since-days N` relists the Congress.gov committee-meeting endpoints (House, Senate
and no-chamber) updated in the last N days, for each Congress the window touches.
`--gpo-since-days N` relists GovInfo CHRG packages modified in the last N days.
Scheduled capture runs it so new hearings reach raw without a reviewed spec (ct-q4e2).
"""
import argparse
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from congress_api.acquisition import gpo as gpo_acq
from congress_api.acquisition import house as house_acq
from congress_api.acquisition import meetings as meetings_acq
from congress_api.acquisition import senate as senate_acq
from congress_api.acquisition.capture_scheduler import CapturePolicy, PACING, resolve_host
from congress_api.acquisition.fetcher import Fetcher, HostPacer
from congress_api.cli.capture_schedule import _default_fetcher_binary
from congress_api.retention.archive_members import ZipLimits
from congress_api.retention.body_store import BodyStore, LocalAdapter, R2Adapter
from congress_api.retention.pipeline_raw import new_run_id
from congress_api.retention.receipt_writer import ReceiptWriter
from congress_api.retention.writer_identity import writer_identity
from congress_shared.dates import year_to_congress

ROOT = Path(__file__).resolve().parents[5]
DEFAULT_SCOPE = ROOT / 'model/registries/capture-scope.json'
MEETING_CHAMBERS = ('house', 'senate', 'nochamber')


def _utc_now(now=None):
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is not None:
        return now.astimezone(timezone.utc)
    return now.replace(tzinfo=timezone.utc)


def _congress_for_utc(moment):
    """Congress number for a UTC timestamp using the constitutional Jan 3 boundary."""
    return year_to_congress((moment - timedelta(days=2)).year)


def recent_meeting_endpoints(since_days, *, now=None):
    """Committee-meeting list windows updated since `since_days` ago, per chamber and Congress."""
    if type(since_days) is not int or since_days < 1:
        raise ValueError('--since-days must be a positive integer')
    now = _utc_now(now)
    start = now - timedelta(days=since_days)
    since = start.strftime('%Y-%m-%dT%H:%M:%SZ')
    congresses = range(_congress_for_utc(start), _congress_for_utc(now) + 1)
    return [{'endpoint': f'https://api.congress.gov/v3/committee-meeting/{congress}/{chamber}',
             'from_date_time': since}
            for congress in congresses for chamber in MEETING_CHAMBERS]


def recent_gpo_since(since_days, *, now=None):
    """GovInfo CHRG collections start timestamp `since_days` ago in UTC."""
    if type(since_days) is not int or since_days < 1:
        raise ValueError('--gpo-since-days must be a positive integer')
    now = _utc_now(now)
    return (now - timedelta(days=since_days)).strftime('%Y-%m-%dT%H:%M:%SZ')


def _house_xml_targets(targets):
    """Validate a small list of exact URLs before making any source requests."""
    if not isinstance(targets, (list, tuple)) or len(targets) > 16:
        raise ValueError('house_xml_targets must be a list of at most 16 reviewed addresses')
    seen = set()
    for target in targets:
        if not isinstance(target, dict) or set(target) != {'event_id', 'url'}:
            raise ValueError('Each House XML target requires event_id and url')
        house_acq.validate_meeting_xml_target(target['event_id'], target['url'])
        if target['url'] in seen:
            raise ValueError('Duplicate House XML target URL')
        seen.add(target['url'])
    return targets


def run_meeting_fetchers(
    *,
    store,
    identity,
    direct,
    provider=None,
    scope_path=DEFAULT_SCOPE,
    resolve=resolve_host,
    pace=None,
    headers=None,
    congress_endpoints=(),
    congress_detail_urls=(),
    gpo_since=None,
    gpo_packages=(),
    house_meetings=(),
    house_xml_targets=(),
    senate_urls=(),
    api_key=None,
    user_agent=None,
    spool_limit=64 << 20,
    write_date=None,
    receipt_batch_size=500,
):
    """Run B14 meeting fetchers through Fetcher + ReceiptWriter + BodyStore with no separate state files."""
    house_xml_targets = _house_xml_targets(house_xml_targets)
    policy = CapturePolicy(scope_path, resolve=resolve)
    policy.require_capture()
    run_id = new_run_id()
    stamp_date = write_date or datetime.now(timezone.utc).date().isoformat()
    writer = ReceiptWriter(
        store,
        identity=identity,
        run_id=run_id,
        write_date=stamp_date,
        archive_limits=ZipLimits(),
        batch_size=(receipt_batch_size or None),
    )
    pace = pace or HostPacer(PACING)
    if headers is None:
        def headers(url):
            fixed = {'User-Agent': user_agent} if user_agent else {}
            if urlsplit(url).hostname in {'api.congress.gov', 'api.govinfo.gov'}:
                key = api_key or os.environ.get('DATA_GOV_API_KEY') or os.environ.get('CONGRESS_GOV_API_KEY')
                if not key:
                    raise ValueError('DATA_GOV_API_KEY is required for API meeting fetches')
                return {**fixed, 'X-Api-Key': key}
            return fixed

    summary = {
        'run_id': run_id,
        'write_date': stamp_date,
        'congress_windows': [],
        'congress_details': [],
        'gpo_packages': [],
        'house_meetings': [],
        'house_xml_targets': [],
        'senate_pages': [],
        'receipt_keys': [],
    }
    watermarks = {}
    try:
        with TemporaryDirectory(prefix='b14-meetings-') as spool:
            fetcher = Fetcher(
                scope=policy,
                direct=direct,
                provider=provider,
                pace=pace,
                directory=spool,
                spool_limit=spool_limit,
                headers=headers,
            )
            discovered_detail_urls = []
            for item in congress_endpoints:
                spec = item if isinstance(item, dict) else {'endpoint': item}
                res = meetings_acq.relist_endpoint_window(
                    fetcher,
                    writer,
                    spec['endpoint'],
                    from_date_time=spec.get('from_date_time'),
                    to_date_time=spec.get('to_date_time'),
                    limit=int(spec.get('limit', 250)),
                    watermarks=watermarks,
                )
                summary['congress_windows'].append(
                    {
                        'endpoint': spec['endpoint'],
                        'complete': res['complete'],
                        'window_advanced': res['window_advanced'],
                        'pages_fetched': res['pages_fetched'],
                        'detail_count': len(res['detail_urls']),
                        'receipt_keys': res['receipt_keys'],
                    }
                )
                summary['receipt_keys'].extend(res['receipt_keys'])
                discovered_detail_urls.extend(res['detail_urls'])

            seen_detail_urls = set()
            for detail_url in [*discovered_detail_urls, *congress_detail_urls]:
                canon_detail = str(detail_url).split('?', 1)[0].rstrip('/')
                if canon_detail in seen_detail_urls:
                    continue
                seen_detail_urls.add(canon_detail)
                res = meetings_acq.fetch_detail_through_raw(fetcher, writer, detail_url)
                summary['congress_details'].append(res)
                summary['receipt_keys'].extend(res['receipt_keys'])

            discovered_gpo_packages = []
            if gpo_since:
                key = api_key or os.environ.get('DATA_GOV_API_KEY') or ''
                gpo_list_receipts = []
                listed_pkgs = list(
                    gpo_acq.list_collection(
                        gpo_since,
                        key,
                        fetcher=fetcher,
                        receipt_writer=writer,
                        receipt_keys=gpo_list_receipts,
                    )
                )
                summary['gpo_listed_count'] = len(listed_pkgs)
                summary['receipt_keys'].extend(gpo_list_receipts)
                discovered_gpo_packages.extend(
                    pkg['packageId'] for pkg in listed_pkgs if isinstance(pkg, dict) and pkg.get('packageId')
                )

            seen_gpo_packages = set()
            for package_id in [*discovered_gpo_packages, *gpo_packages]:
                if package_id in seen_gpo_packages:
                    continue
                seen_gpo_packages.add(package_id)
                res = gpo_acq.fetch_package_through_raw(fetcher, writer, package_id)
                summary['gpo_packages'].append(res)
                summary['receipt_keys'].extend(res['receipt_keys'])

            for meeting in house_meetings:
                res = house_acq.fetch_through_raw(fetcher, writer, meeting)
                summary['house_meetings'].append(res)
                summary['receipt_keys'].extend(res['receipt_keys'])

            for target in house_xml_targets:
                res = house_acq.fetch_meeting_xml_through_raw(fetcher, writer, **target)
                summary['house_xml_targets'].append(res)
                summary['receipt_keys'].extend(probe['receipt_key'] for probe in res['probes'])

            for page_url in senate_urls:
                res = senate_acq.fetch_page_through_raw(fetcher, writer, page_url)
                summary['senate_pages'].append(res)
                summary['receipt_keys'].extend(res['receipt_keys'])
    finally:
        writer.flush()
    summary['receipt_keys'] = list(dict.fromkeys(summary['receipt_keys']))
    return summary


def main(argv=None, *, now=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--spec', type=Path, help='JSON specification of B14 meeting targets to fetch')
    parser.add_argument('--local-store', type=Path, help='Local create-only body/receipt store root')
    parser.add_argument('--bucket', default='congressional-tech-raw')
    parser.add_argument('--scope', type=Path, default=DEFAULT_SCOPE)
    parser.add_argument('--gpo-package', action='append', default=[])
    parser.add_argument('--senate-url', action='append', default=[])
    parser.add_argument('--congress-detail-url', action='append', default=[])
    parser.add_argument('--fetcher-binary', type=Path, default=_default_fetcher_binary())
    parser.add_argument('--user-agent', help='Fixed User-Agent header for every source request')
    parser.add_argument('--since-days', type=int,
                        help='Also relist committee meetings updated in the last N days (current Congress)')
    parser.add_argument('--gpo-since-days', type=int,
                        help='Also relist GovInfo CHRG packages modified in the last N days')
    parser.add_argument('--receipt-batch-size', type=int,
                        default=int(os.environ.get('CAPTURE_RECEIPT_BATCH_SIZE', '500')),
                        help='Batch up to N capture receipt lines per family into one .jsonl.gz object (0 disables batching)')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    if args.receipt_batch_size < 0:
        parser.error('--receipt-batch-size must be nonnegative')

    spec_data = json.loads(args.spec.read_text(encoding='utf-8')) if args.spec else {}
    current_time = _utc_now(now)
    if args.since_days is not None:
        spec_data['congress_endpoints'] = [*spec_data.get('congress_endpoints', ()),
                                           *recent_meeting_endpoints(args.since_days, now=current_time)]
    if args.gpo_since_days is not None:
        spec_data['gpo_since'] = recent_gpo_since(args.gpo_since_days, now=current_time)
    if not args.apply and args.local_store is None:
        plan_report = {
            'status': 'planned',
            'scope': str(args.scope),
            'gpo_since': spec_data.get('gpo_since'),
            'gpo_packages': list(spec_data.get('gpo_packages', ())) + list(args.gpo_package),
            'senate_urls': list(spec_data.get('senate_urls', ())) + list(args.senate_url),
            'congress_detail_urls': list(spec_data.get('congress_detail_urls', ())) + list(args.congress_detail_url),
            'house_meetings': list(spec_data.get('house_meetings', ())),
            'house_xml_targets': list(_house_xml_targets(spec_data.get('house_xml_targets', ()))),
            'congress_endpoints': list(spec_data.get('congress_endpoints', ())),
        }
        print(json.dumps(plan_report, indent=2, sort_keys=True))
        return plan_report

    if args.local_store is not None:
        store = BodyStore(LocalAdapter(args.local_store))
        identity = dict(
            job='b14-meeting-fetchers',
            commit=spec_data.get('commit') or '0' * 40,
            lockfile_digest=spec_data.get('lockfile_digest') or '0' * 64,
        )
    else:
        identity = writer_identity(ROOT, 'b14-meeting-fetchers')
        from congress_shared.storage import connect_r2
        store = BodyStore(
            R2Adapter(
                connect_r2(bucket=args.bucket, retries={'mode': 'adaptive', 'max_attempts': 10}),
                args.bucket,
            )
        )

    import requests
    from congress_api.transport.raw_adapters import DirectAdapter, ProviderAdapter
    from congress_api.transport.rust_fetch import RustFetcher
    with ExitStack() as stack:
        if args.fetcher_binary and Path(args.fetcher_binary).is_file():
            session = stack.enter_context(RustFetcher(args.fetcher_binary))
        else:
            session = requests.Session()
        provider_session = requests.Session() if os.environ.get('ZYTE_TOKEN') else None
        provider = None
        if provider_session is not None:
            from congress_api.transport import zyte
            provider = ProviderAdapter(
                lambda payload: provider_session.post(
                    zyte.API,
                    json=payload,
                    auth=(zyte.token(), ''),
                    stream=True,
                    allow_redirects=False,
                    timeout=(15, 300),
                )
            )

        result = run_meeting_fetchers(
            store=store,
            identity=identity,
            direct=DirectAdapter(session),
            provider=provider,
            scope_path=args.scope,
            congress_endpoints=spec_data.get('congress_endpoints', ()),
            congress_detail_urls=list(spec_data.get('congress_detail_urls', ())) + list(args.congress_detail_url),
            gpo_since=spec_data.get('gpo_since'),
            gpo_packages=list(spec_data.get('gpo_packages', ())) + list(args.gpo_package),
            house_meetings=spec_data.get('house_meetings', ()),
            house_xml_targets=spec_data.get('house_xml_targets', ()),
            senate_urls=list(spec_data.get('senate_urls', ())) + list(args.senate_url),
            user_agent=args.user_agent,
            receipt_batch_size=(args.receipt_batch_size or None),
        )
    print(json.dumps(result, indent=2, sort_keys=True))
    if (any(not w.get('complete') for w in result.get('congress_windows', ()))
            or any(not d.get('complete') or d.get('outcome') not in ('stored', 'unchanged')
                   for d in result.get('congress_details', ()))):
        sys.exit(1)
    return result


if __name__ == '__main__':
    main()
