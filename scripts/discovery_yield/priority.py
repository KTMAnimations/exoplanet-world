"""Auditable transit-sensitivity proxy; not planet occurrence or probability."""
import math

VERSION = 'transit-sensitivity-1'


def sensitivity(star, sectors):
    """Relative depth SNR for equal planet radii and comparable exposure/noise.

    Depth scales as R_star^-2, photon noise as 10^(0.2*Tmag), and independent
    exposure as sqrt(N). Contamination dilutes the target signal. Stellar
    variability, transit geometry and planet occurrence are not estimated here.
    Missing radius/magnitude supplies no bonus. Missing contamination leaves
    dilution uncorrected; this is an explicitly limited ranking experiment.
    """
    radius, magnitude = star.get('radius'), star.get('tmag')
    if (not all(isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v)
                for v in (radius, magnitude)) or not .05 <= radius <= 100 or not -5 <= magnitude <= 25):
        return None
    contamination = star.get('contamination')
    if not isinstance(contamination, (float, int)) or not math.isfinite(contamination) or contamination < 0:
        contamination = 0.
    log2_snr = .5 * math.log2(max(1, sectors)) - 2 * math.log2(radius) - .2 * math.log2(10) * (magnitude-10) - math.log2(1+contamination)
    return {'policy': VERSION, 'log2_relative_snr': log2_snr,
            'priority_bonus': min(6., max(-6., 2*log2_snr)),
            'assumptions': 'Equal planet radii; photon-limited comparable exposure; no variability or occurrence model.'}
