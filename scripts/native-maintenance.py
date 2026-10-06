#!/usr/bin/env python3
"""Use the installed, reviewed receiver's allowlisted retention logic."""
import runpy

if __name__ == '__main__':
    receiver = runpy.run_path('/usr/local/sbin/exoplanet-world-deploy')
    receiver['maintenance']()
