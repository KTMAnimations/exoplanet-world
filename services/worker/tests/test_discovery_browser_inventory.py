import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, MagicMock
from app.discovery.manager import DiscoveryManager


class ImmediateThread:
    def __init__(self, target, **_kwargs): self.target = target
    def start(self): self.target()
    def is_alive(self): return False


class VolunteerInventory(unittest.TestCase):
    def test_observation_priority_still_allows_bounded_remote_inventory(self):
        with TemporaryDirectory() as root, patch.dict(os.environ, {'EXOPLANET_WORLD_WORK_ROOT':root}):
            manager=DiscoveryManager(reductions_busy=lambda:True)
            with patch('app.discovery.execution.WorkerPool') as pool, \
                 patch('app.discovery.manager.Thread',ImmediateThread), \
                 patch('app.discovery.survey.enabled',return_value=True), \
                 patch('app.discovery.contribution.capacity',return_value=1), \
                 patch('app.discovery.remote.maintain'), \
                 patch.object(manager,'drain_stages') as drain, \
                 patch('app.discovery.survey.watch_new_data') as watch, \
                 patch('app.discovery.survey.advance',side_effect=lambda _manager:manager.stopping.set()) as advance:
                manager._loop()
            advance.assert_called_once()
            pool.return_value.tick.assert_called_once_with(True,True)
            pool.return_value.stop.assert_called_once()
            drain.assert_not_called();watch.assert_not_called()


if __name__=='__main__': unittest.main()
