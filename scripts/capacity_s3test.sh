#!/bin/bash
# S3Store and storemove against a real S3 HTTP server on this machine (Package L). Run as root inside the test
# database's lock, from the tree copy:   flock /tmp/vdr-pytest.lock scripts/capacity_s3test.sh /tmp/vdr-capacity
#
# MinIO was the plan, but its community binaries are no longer published (dl.min.io answers 410 Gone, 23 Nov 2026:
# "archived and no longer maintained"). The stand-in is moto's S3 server (Apache-2.0, from PyPI, pinned in the
# throwaway venv /tmp/vdr-capacity-venv): real HTTP, SigV4, multipart and Content-MD5 checks through boto3.
# Bound to 127.0.0.1 only, stopped by its PID, everything under /tmp removed after.
set -u
TREE=${1:?tree}; PORT=19733; R=/tmp/vdr-capacity-s3; V=/tmp/vdr-capacity-venv; PY=/srv/dataroom/backend/.venv/bin/python
rm -rf $R; mkdir -p $R/lib
$V/bin/pip install -q --disable-pip-version-check --no-deps --target $R/lib -r $TREE/backend/requirements-s3.txt || exit 1
$V/bin/python -c "from moto.server import ThreadedMotoServer as S; import time; s = S(ip_address='127.0.0.1', port=$PORT); s.start(); time.sleep(10**6)" > $R/s3.log 2>&1 &
PID=$!; echo $PID > $R/pid
for _ in $(seq 50); do curl -s -o /dev/null http://127.0.0.1:$PORT && break; sleep 0.2; done
export AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=testsecret
$V/bin/python -c "import boto3; boto3.client('s3', endpoint_url='http://127.0.0.1:$PORT', region_name='us-east-1').create_bucket(Bucket='vdr-test')"
export VDR_TEST_S3_ENDPOINT=http://127.0.0.1:$PORT VDR_TEST_S3_BUCKET=vdr-test VDR_TEST_S3_KEY_ID=test VDR_TEST_S3_SECRET=testsecret
export PYTHONPATH=$R/lib
env VDR_TREE=$TREE /tmp/vdr-test1-capacity.sh tests/test_capacity.py -k "s3 or storemove or hot_cache" -p no:cacheprovider -W ignore -rfE -v 2>&1 | tail -15
# timings against the server: put/get of 1, 10 and 100 MB, and a storemove of a copy of the test store
cd $TREE/backend && PYTHONPATH=$R/lib $PY - <<PYEOF
import os, time, hashlib, tempfile
from pathlib import Path
from dataroom import storage, storemove
e = {"VDR_STORE": "s3", "VDR_STORE_DIR": "$R/store", "VDR_S3_ENDPOINT": "http://127.0.0.1:$PORT", "VDR_S3_BUCKET": "vdr-test",
     "VDR_S3_KEY_ID": "test", "VDR_S3_SECRET": "testsecret", "VDR_S3_PREFIX": "timing", "VDR_S3_CACHE_GB": "1"}
st = storage.from_env(env=e)
for mb in (1, 10, 100):
    data = os.urandom(mb * 1024 * 1024)
    src = Path("$R/blob"); src.write_bytes(data)
    t = time.perf_counter(); st.put_path(f"files/t/{mb}.bin", src); put = time.perf_counter() - t
    t = time.perf_counter(); a = st.get(f"files/t/{mb}.bin"); hit = time.perf_counter() - t
    st.cache.drop(f"files/t/{mb}.bin")
    t = time.perf_counter(); b = st.get(f"files/t/{mb}.bin"); miss = time.perf_counter() - t
    assert a == b == data
    print(f"{mb:>4} MB  put {put*1000:7.0f} ms   get from hot cache {hit*1000:6.1f} ms   get from bucket {miss*1000:7.0f} ms")
    src.unlink(); st.delete(f"files/t/{mb}.bin")
PYEOF
kill $PID; sleep 1; kill -0 $PID 2>/dev/null && kill -9 $PID
rm -rf $R
echo "s3 server stopped, $R removed"
