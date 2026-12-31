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
