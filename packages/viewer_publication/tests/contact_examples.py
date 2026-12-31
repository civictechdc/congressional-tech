"""Synthetic public-contact controls, independent of the model patterns."""

DOMAINS = (
    'gmail.com', 'yahoo.com', 'hotmail.com', 'aol.com', 'outlook.com', 'icloud.com',
    'comcast.net', 'verizon.net', 'protonmail.com', 'proton.me', 'me.com', 'live.com',
    'msn.com', 'sbcglobal.net', 'att.net', 'cox.net', 'earthlink.net', 'ymail.com',
)
MAILBOXES = ' '.join('fixture+case@' + domain.upper() for domain in DOMAINS)
OFFICIAL = ' '.join([
    'Committee channel', 'staff@' + 'mail.house.gov', 'office@' + 'senate.gov',
    'contact@' + 'fixture.gov', 'Mobile: 202-' + '225-0100', 'Home: (202) ' + '224-0101',
    '+1 202 ' + '226 0102', '202.' + '228.0103', 'https://www.youtube.com/@FixtureCommittee',
])

# The separator belongs to the public locator, even when a phone and a
# mailbox look like a single dotted local part.
MAIL_CONTEXTS = [
    'https://committee.house.gov/contact/',
    'https://docs.house.gov/item?email=',
    'Visit www.house.gov/',
    'Phone/Email: 202-' + '225-0100/',
    'Call (202) ' + '225-0100.',
]
MAIL_CASES = [(prefix + 'fixture.case+tag@' + 'gmail.com', prefix + '[email redacted]')
              for prefix in MAIL_CONTEXTS]
