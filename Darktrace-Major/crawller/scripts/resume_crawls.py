"""Re-run crawls that were interrupted by a crash (see D-014).

Run this at start-up, when no worker is mid-crawl.
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.pipeline.runner import resume_interrupted_crawls

if __name__ == "__main__":
    print(json.dumps(resume_interrupted_crawls(), indent=2, default=str))
