"""Select native classifier inputs without consulting model outcomes or labels."""
from app.discovery.hypothesis_groups import group_hypotheses

VERSION = 'raven-original-input-tie-priority-1'


def select_hypotheses(hypotheses, coverage):
    """Prefer original BLS measurements only after coverage and SNR tie.

    Preserve every optional fit as a member or a separate hypothesis. Run the
    existing direct-overlap grouping again with the declared tie priority;
    replacing an anchor afterward would invalidate its overlap evidence.
    """
    aliases, prepared = {}, []
    identities = set()
    for row in hypotheses:
        identity, variant = row['id'], row['variant']
        if not isinstance(identity, str) or not identity or identity in identities:
            raise ValueError('Hypothesis IDs must be unique nonempty strings')
        if variant not in ('original', 'fitted'):
            raise ValueError('Declare an original or fitted measurement')
        identities.add(identity)
        alias = ('0:' if variant == 'original' else '1:') + identity
        aliases[alias] = identity
        prepared.append({**row, 'id': alias})
    result = group_hypotheses(prepared, coverage)
    for group in result['groups']:
        group['anchor_id'] = aliases[group['anchor_id']]
        group['member_ids'] = [aliases[value] for value in group['member_ids']]
        for link in group['links']:
            link['member_id'] = aliases[link['member_id']]
    result['selection_version'] = VERSION
    result['selection_scope'] = ('Observed span, sectors, measured search SNR, original BLS before optional fit, '
                                 'then stable identity. No model outcomes, vetting outcomes or reference labels. '
                                 'Every measurement retained; not a calibrated classification rule.')
    return result
