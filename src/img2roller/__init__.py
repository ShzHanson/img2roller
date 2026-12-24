"""img2roller - turn a picture into a 3D-printable roller stamp.

Importing this package must stay cheap and dependency-free: the Blender job
(``img2roller/blender_job.py``) runs inside Blender's own Python, which has no
OpenCV or Pillow, and only ``contracts`` may be imported from there.
"""

__version__ = "0.1.1"
