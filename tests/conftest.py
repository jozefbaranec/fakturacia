import os
import tempfile

# Point the app at a throwaway database before anything imports app.db
os.environ["FAKTURACIA_DATA"] = tempfile.mkdtemp(prefix="fakturacia-test-")
