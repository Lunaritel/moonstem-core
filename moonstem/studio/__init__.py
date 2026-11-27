"""Moonstem Studio: a desktop window for seeing the memory.

`python -m moonstem studio` opens it. The window is pywebview: a real app window that draws an
HTML/JS interface with the Edge engine built into Windows. The page calls the Python methods of
`StudioApi` directly through pywebview's bridge, so there is no web server and nothing to reach
from outside.
"""
from .api import StudioApi  # noqa: F401
