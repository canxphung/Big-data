#!/usr/bin/env python
import os
import sys
import unittest

AI_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if AI_ROOT not in sys.path:
    sys.path.insert(0, AI_ROOT)

if __name__ == "__main__":
    loader = unittest.TestLoader()
    suite = loader.discover(os.path.dirname(__file__), pattern="test_*.py")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
