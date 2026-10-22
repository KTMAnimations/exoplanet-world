"""Catalog disposition policy; a machine detection is not a confirmed planet."""


def period_matches(period, signals):
    return [{**signal, 'period_ratio': period / signal['period']} for signal in signals
            if signal.get('period') and signal['period'] > 0
            and any(abs(period / signal['period'] / harmonic - 1) < .01 for harmonic in (.5, 1., 2.))]


def catalog_class(matches):
    if not matches:
        return 'unmatched'
    dispositions = {str(m.get('disposition') or '').strip().upper() for m in matches}
    if any(m.get('source') == 'Confirmed' for m in matches) or dispositions & {'CP', 'KP', 'CONFIRMED', 'CONFIRMED PLANET', 'KNOWN PLANET'}:
        return 'confirmed'
    if dispositions & {'FP', 'FA', 'EB', 'FALSE POSITIVE', 'FALSE ALARM', 'ECLIPSING BINARY'}:
        return 'rejected'
    return 'unresolved'


def followup_eligible(candidate):
    return catalog_class(candidate.get('matches', [])) in {'unmatched', 'unresolved'} and candidate.get('vetting', {}).get('status') != 'concern'
