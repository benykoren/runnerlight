"""Runnerlight: CI runners for GitLab in networks that nothing outside can reach."""
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(os.path.dirname(_HERE), "VERSION"), encoding="ascii") as _file:
    __version__ = _file.read().strip()
