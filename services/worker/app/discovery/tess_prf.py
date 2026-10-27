"""Complete calibration-grid assembly for the pinned transit-diffImage model.

The upstream 2b131991 loader overwrites columns in its 5x5 grid. This adapter
retains all tiles while preserving its inverse-distance weights, normalization,
interpolation and detector-coordinate conventions. Fitting remains upstream.
"""
import numpy as np
from scipy.interpolate import RectBivariateSpline
from transitDiffImage.tessprfmodel import SimpleTessPRF

GRID_VERSION = 'complete-prf-grid-1'


class CompleteGridTessPRF(SimpleTessPRF):
    def _prepare_prf(self):
        early = self.sector < 4
        if early:
            stamp = '2018243163600' if self.camera == 1 or (self.camera == 2 and self.ccd < 4) else '2018243163601'
        elif self.camera == 1 and self.ccd == 1:
            stamp = '2019107181900'
        else:
            stamp = '2019107181901' if self.camera <= 2 or (self.camera == 3 and self.ccd == 1) else '2019107181902'
        sector = 1 if early else 4
        if self.prfFileLocation is None:
            directory = f'https://archive.stsci.edu/missions/tess/models/prf_fitsfiles/start_s000{sector}/cam{self.camera}_ccd{self.ccd}/'
        else:
            directory = f'{self.prfFileLocation}start_s000{sector}/tess_prf_camera_{self.camera}/cam{self.camera}_ccd{self.ccd}/'
        prefix = f'{directory}tess{stamp}-prf-{self.camera}-{self.ccd}'
        tiles = []
        for row in (1, 513, 1025, 1536, 2048):
            for column in (45, 557, 1069, 1580, 2092):
                tiles.append(self._read_prf_calibration_file(f'{prefix}-row{row:04d}-col{column:04d}.fits'))
        shape = np.shape(tiles[0][0])
        spacing = np.asarray(tiles[0][3:], dtype=float)
        if len(shape) != 2 or not np.all(np.isfinite(spacing)) or np.any(spacing <= 0):
            raise ValueError('Invalid PRF calibration dimensions or spacing.')
        center = np.array([self.column + self.shape[1]/2, self.row + self.shape[0]/2])
        combined = np.zeros(shape, dtype=np.float32)
        for image, column, row, dx, dy in tiles:
            if np.shape(image) != shape or not np.all(np.isfinite(image)) or not np.all(np.isfinite([column, row, dx, dy])) or not np.allclose([dx, dy], spacing, rtol=0, atol=0):
                raise ValueError('Inconsistent or invalid PRF calibration tile.')
            # Upstream stores calibration coordinates as float32.
            position = np.asarray([column, row], dtype=np.float32)
            distance = max(float(np.linalg.norm(center-position)), 1e-6)
            combined += image / distance
        normalization = np.sum(combined) * np.float32(spacing[0]) * np.float32(spacing[1])
        if not np.isfinite(normalization) or normalization <= 0:
            raise ValueError('PRF calibration has no finite positive normalization.')
        combined /= normalization
        x = (np.arange(shape[1]) + .5 - shape[1]/2) * np.float32(spacing[0])
        y = (np.arange(shape[0]) + .5 - shape[0]/2) * np.float32(spacing[1])
        columns = np.arange(self.column+1, self.column+self.shape[1]+1)
        rows = np.arange(self.row+1, self.row+self.shape[0]+1)
        return columns, rows, RectBivariateSpline(y, x, combined), combined
