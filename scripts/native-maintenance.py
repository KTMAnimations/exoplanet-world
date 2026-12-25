#!/usr/bin/env python3
"""runs the installed receiver retention"""
import runpy

if __name__ == '__main__':
    receiver = runpy.run_path('/usr/local/sbin/exoplanet-world-deploy')
    receiver['maintenance']()
