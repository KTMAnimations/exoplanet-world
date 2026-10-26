"""Lightweight review identity and applicability for queue indexing."""

VERSION = 'whole-native-GLS-review-v4-reference-scope-20261026'
REVIEW_VERSIONS = frozenset({VERSION, 'whole-native-GLS-review-v4-validation-preflight-20261025'})


def needs_repair(result):
    references = result.get('reference_covered_sectors', [])
    return (result.get('covariance_review', {}).get('state') == 'out_of_domain'
            and len(references) == 1
            and result.get('analysis_lanes', {}).get('baseline', {}).get('covered_sectors') == references
            and any(p.get('sector') == references[0] and p.get('pipeline') == 'SPOC'
                    for p in result.get('products', [])))
