"""Privacy filters retained from the verified November 27 archive publisher."""
import re
import collections
import math

REDACTIONS = [('private_key', re.compile('-----BEGIN [^-\\n]*PRIVATE KEY-----[\\s\\S]*?-----END [^-\\n]*PRIVATE KEY-----'), '[private key redacted]'), ('api_token', re.compile('\\b(?:sk-[A-Za-z0-9_-]{20,}|sb_(?:secret|publishable)_[A-Za-z0-9_-]{16,}|AIza[A-Za-z0-9_-]{30,}|(?:lin_api_|ntn_|secret_)[A-Za-z0-9_-]{20,}|github_pat_[A-Za-z0-9_]{12,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{12,}|AKIA[A-Z0-9]{16})\\b'), '[credential redacted]'), ('jwt', re.compile('\\beyJ[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]+\\b'), '[token redacted]'), ('authorization', re.compile('(?i)(authorization\\s*[:=]\\s*)[\\"\\x27]?(?:bearer|basic)\\s+[A-Za-z0-9._~+/=-]+'), '\\1[authorization redacted]'), ('url_password', re.compile('([a-z][a-z0-9+.-]*://[^:\\s/@]+:)[^@\\s/]+(@)', re.I), '\\1[password redacted]\\2'), ('secret_assignment', re.compile('(?im)(\\b(?:[A-Za-z0-9_-]*(?:SECRET|PASSWORD|API_KEY|API_TOKEN|ACCESS_TOKEN|AUTH_TOKEN|PRIVATE_KEY|SERVICE_ROLE_KEY)[A-Za-z0-9_-]*|api[_-]?key|client[_-]?secret|password|access[_-]?token|token|credential)\\b[\\"\\x27]?\\s*[:=]\\s*)[^\\r\\n]{3,}'), '\\1[credential value redacted]'), ('email', re.compile('(?i)\\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\\.[A-Z]{2,}\\b'), '[email redacted]'), ('phone', re.compile('(?<![0-9A-Za-z])(?:\\+?1[-. ]?)?(?:\\(\\d{3}\\)|\\d{3})[-. ]\\d{3}[-. ]\\d{4}(?!\\d)'), '[phone redacted]'), ('plain_phone', re.compile('\\b(?:1)?[2-9]\\d{2}[2-9]\\d{6}\\b'), '[phone redacted]'), ('ssn', re.compile('\\b\\d{3}-\\d{2}-\\d{4}\\b'), '[personal identifier redacted]'), ('vin', re.compile('\\b[A-HJ-NPR-Z0-9]{17}\\b'), '[VIN redacted]'), ('customer_field', re.compile('(?im)(\\b(?:customer[_ -]?(?:full[_ -]?|first[_ -]?|last[_ -]?)?name|date[_ -]?of[_ -]?birth|ssn|social[_ -]?security[_ -]?(?:number)?)[\\"\\x27]?\\s*[:=]\\s*)[^\\r\\n]{2,}'), '\\1[personal data redacted]'), ('personal_field', re.compile('(?im)(\\b(?:(?:customer|buyer|seller|borrower)[_ -]?(?:full[_ -]?|first[_ -]?|last[_ -]?)?name|(?:full|first|last)[_ -]name|(?:bank[_ -]?)?account[_ -]number|routing[_ -]number|driver[_ -]?license[_ -]?(?:number)?)[\\"\\x27]?\\s*[:=]\\s*)[^\\r\\n]{2,}'), '\\1[personal data redacted]'), ('embedded_binary', re.compile('data:[A-Za-z0-9.+/-]+;base64,[A-Za-z0-9+/=]+'), '[binary attachment omitted]')]

def sanitize(text):
    counts = collections.Counter()
    for name, pattern, replacement in REDACTIONS:
        text, n = pattern.subn(replacement, text)
        if n:
            counts[name] += n

    def opaque(match):
        value = match.group(0)
        if re.fullmatch('[0-9a-fA-F-]+', value):
            return value
        frequencies = collections.Counter(value)
        entropy = -sum((n / len(value) * math.log2(n / len(value)) for n in frequencies.values()))
        if entropy >= 4.7 and len(value) >= 32:
            counts['opaque_credential'] += 1
            return '[opaque token redacted]'
        return value
    text = re.sub('\\b[A-Za-z0-9_-]{32,}\\b', opaque, text)
    if re.fullmatch('\\s*\\d{6}(?:\\d{2})?\\s*', text):
        text = '[one-time code redacted]'
        counts['one_time_code'] += 1
    return (text, counts)
