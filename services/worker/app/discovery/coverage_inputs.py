"""Resolve public observing coverage without consulting expected transits.

The user's exact original products remain a separate reference extraction.
Supplemental products are grouped by archive pipeline, choosing one reduction
per sector within each group. Different reductions never become extra photons
in a combined light curve.
"""
import hashlib
import json

from . import archive

VERSION = 'tess-coverage-inputs-1'


def plan_inputs(tic, reference_products, inventory):
    tic = archive.tic_id(tic)
    if not reference_products:
        raise ValueError('At least one exact reference product is required.')
    reference_sectors = []
    for product in reference_products:
        if (not archive.valid_light_curve(product)
                or archive.tic_id(product['target_name']) != tic):
            raise ValueError('Reference product belongs to another target or unsupported extraction.')
        sector = int(product['sequence_number'])
        if sector < 1 or sector != float(product['sequence_number']) or sector in reference_sectors:
            raise ValueError('Reference products need distinct positive integer sectors.')
        reference_sectors.append(sector)
    rows = []
    for product in inventory:
        if not archive.valid_light_curve(product):
            continue  # An archive listing can also contain non-light-curve products.
        if archive.tic_id(product['target_name']) != tic:
            raise ValueError('Host inventory contains another target.')
        sector = int(product['sequence_number'])
        if sector < 1 or sector != float(product['sequence_number']):
            raise ValueError('Host inventory contains an invalid sector.')
        rows.append(product)
    reference = sorted(reference_products, key=lambda p: int(p['sequence_number']))
    groups = [{'name': 'reference', 'role': 'reference', 'products': reference,
               'sectors': sorted(reference_sectors),
               'pipelines': sorted({p['provenance_name'] for p in reference})}]
    for pipeline in archive.SOURCES:
        available = sorted({int(p['sequence_number']) for p in rows if p['provenance_name'] == pipeline})
        if not available:
            continue
        selected = archive.select_manifest_products(rows, tic, available, pipeline)
        # Exact duplicate groups have no additional observations or extraction.
        if {archive.product_identity(p) for p in selected} == {archive.product_identity(p) for p in reference}:
            groups[0].setdefault('equivalent_inventory_groups', []).append(pipeline)
            continue
        groups.append({'name': pipeline, 'role': 'supplemental', 'products': selected,
                       'sectors': available, 'pipelines': [pipeline]})
    return {'version': VERSION, 'tic': tic, 'reference_extraction': 'reference',
            'reference_sectors': sorted(reference_sectors), 'extractions': groups,
            'available_sectors': sorted({int(p['sequence_number']) for p in rows}),
            'reference_products_absent_from_inventory': [archive.product_identity(p) for p in reference
                if archive.product_identity(p) not in {archive.product_identity(x) for x in rows}],
            'inventory_sha256': hashlib.sha256(json.dumps(inventory, sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
            'selection_evidence': 'Archive target, pipeline, sector, product version and cadence metadata only; no flux or transit ephemerides.'}


def resolve_inputs(tic, reference_products):
    """Read every archive page before selecting independent extractions."""
    tic = archive.tic_id(tic)
    rows, page = [], 1
    while True:
        payload = archive.observations(tic, source='auto', page=page, size=500)
        rows.extend(payload['data'])
        pages = int(payload.get('paging', {}).get('pagesFiltered', 1))
        if page >= pages:
            break
        if page >= 20:
            raise archive.ArchiveError('Target product listing exceeds the bounded archive budget.')
        page += 1
    return plan_inputs(tic, reference_products, rows), rows
