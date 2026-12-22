"""Root-only backup, invoked with the service environment by systemd."""
from datetime import datetime, timedelta
import os
from pathlib import Path
import shutil
import subprocess
import tarfile

os.umask(0o077)
root = Path('/var/backups/podcast')
root.mkdir(exist_ok=True, mode=0o700)
stamp = datetime.utcnow().strftime('%Y%m%dT%H%M%SZ')
target = root / stamp
target.mkdir(mode=0o700)
# Config file keeps the database password out of the process command line.
config = target / 'mongo.yml'
import json
config.write_text('uri: ' + json.dumps(os.environ['MONGO_URI']) + '\n')
try:
    subprocess.run(['mongodump', '--config=' + str(config), '--archive=' + str(target / 'database.gz'), '--gzip'], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
finally:
    config.unlink(missing_ok=True)
with tarfile.open(target / 'files.tar.gz', 'w:gz') as archive:
    archive.add('/var/lib/podcast/runtime', arcname='runtime')
    archive.add('/var/lib/podcast/media', arcname='media')
shutil.copy2('/etc/podcast/podcast.env', target / 'podcast.env')
for old in root.iterdir():
    if old.is_dir() and len(old.name) == 16 and old.name.endswith('Z') and datetime.utcfromtimestamp(old.stat().st_mtime) < datetime.utcnow() - timedelta(days=14):
        shutil.rmtree(old)
print('Podcast backup completed:', stamp)
