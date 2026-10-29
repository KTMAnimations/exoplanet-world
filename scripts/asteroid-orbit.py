#!/usr/bin/env python3
"""Compute a preliminary orbit from measured positions, entirely on this device."""
import argparse
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'services/worker'))
from app.asteroids.orbits import solve_json
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('input', type=Path, help='JSON specification or downloaded orbit record')
parser.add_argument('--output', type=Path)
args = parser.parse_args()
data = json.loads(args.input.read_text())
result = solve_json(json.dumps(data.get('specification', data)))+'\n'
if args.output: args.output.write_text(result)
else: print(result, end='')
