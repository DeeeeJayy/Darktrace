"""Create all database tables."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.registry import models  # noqa: F401  (registers tables on Base.metadata)
from src.registry.db import Base, engine

if __name__ == "__main__":
    Base.metadata.create_all(bind=engine)
    print("Database tables created.")
