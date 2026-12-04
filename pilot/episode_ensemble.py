"""Render one privately supplied 12-part, five-second 480p H3 sample."""
import base64
import concurrent.futures
import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jsonschema import Draft202012Validator

sys.path.insert(0, "protoface/ep01-c01")
from private_transport import seal, unseal
sys.path.insert(0, "protoface/ep01")
def fetch_video(url, target):
    if not url.startswith("https://"): raise ValueError("Invalid video URL")
    with httpx.stream("GET",url,timeout=150,follow_redirects=True) as response:
        response.raise_for_status()
        with target.open("wb") as out:
            for chunk in response.iter_bytes(): out.write(chunk)

BRANCH = os.environ["GITHUB_REF_NAME"]
RID = os.environ["GITHUB_RUN_ID"]
ROOT = "https://api.github.com/repos/" + os.environ["GITHUB_REPOSITORY"] + "/contents/pilot/transfer/" + RID + "/"
MODEL = "minimax/minimax-h3"
RETURN = b"""-----BEGIN PUBLIC KEY-----
MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAwc4ozlOSGBGFcU+zQs1A
CKMsgOrQVACra58ioNF3UscXdrcVb4ZaHtiyKCD6rQvsxKt7wKpVB4rzz4U+HK9g
i38V2nC3DDG+a7a2lDmBVQhGo1n1I9sxCn7APCuY04HKKga+CTogJMuSRMZH8wQs
RD6FUjyOmxJgsC5NfumGFLs0c3dYe3gNVD/7Tb3dhZju/Vz8I71BoUxXzVkDj/Kj
V5y2ZYm5NwHQ2ODU9DSW3BPWUDWEpUQckOLLfQCxY0c3VOR2dPvAqpmg+VfEmjHE
Ys9TkgHUDlLnDgMeMhbqTnMhqdallMZ17NBJ4IqdX448kDI92vn81eKydv7x6P9g
7SKrPZpBMUOFo0WqF69y3AQLmafX9wrkmYTrXgKLwblONP8S/1IzV6CJyC2E9okP
nU8sF5gdz4pDYhKgv0JGtQg0saoM2/0FS68xJxLvpyf7jtlVJckk4EIQXWNv8MvU
XnyRlM0Qk2ZPZVhvHHIJtgzXHJxnBfofcBdYTueVVLfxAgMBAAE=
-----END PUBLIC KEY-----
"""
gh = httpx.Client(headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"]}, timeout=60)
pf = httpx.Client(base_url="https://api.protoface.com", headers={"Authorization": "Bearer " + os.environ["PROTOFACE_API_KEY"]}, timeout=90)
lock = threading.Lock()

def put(path, raw):
    if isinstance(raw, str):
        raw = raw.encode()
    with lock:
        res = gh.put(ROOT + path, json={"message": "Transfer sample job data", "branch": BRANCH, "content": base64.b64encode(raw).decode()})
        if res.status_code != 201:
            raise RuntimeError("Job transport write HTTP " + str(res.status_code))

def api(method, path, **kwargs):
    resp = pf.request(method, path, **kwargs)
    if resp.is_error:
        raise RuntimeError("Provider HTTP " + str(resp.status_code) + " on " + method + " " + path.split("?")[0])
    return resp.json()

def read_packet(name):
    r = gh.get(ROOT + name, params={"ref":BRANCH}, headers={"Accept":"application/vnd.github.raw+json"})
    if r.status_code == 404: return None
    r.raise_for_status()
    return r.content

if not os.environ.get("PROTOFACE_API_KEY"):
    raise SystemExit("Missing repository credential")
model = api("GET", "/v1/models/" + MODEL)
schema = model["request_schemas"]["video.general"]
pricing = model.get("pricing",{})
print("H3 availability", model.get("available"), "five-second schema", schema.get("properties",{}).get("duration_seconds"),flush=True)
if not model.get("available"): raise SystemExit("H3 unavailable")
price = 5 * pricing["qualities"]["480p"]["credits_per_second"]
for addon in pricing.get("add_ons", []):
    if addon.get("id") == "reference_image":
        spec = addon["by_quality"]["480p"]
        price += max(0, 1 - spec.get("included",0)) * spec["credits_each"]
quota = api("GET","/v1/billing/quota")
if quota.get("balance_credits",0)<10*price: raise SystemExit("Insufficient provider balance for ten five-second clips")
key = rsa.generate_private_key(public_exponent=65537,key_size=3072)
priv = key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption())
put("ready.json", json.dumps({"key":key.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo).decode(),"schema":schema,"price_per_segment":price}))
deadline=time.monotonic()+1800
while time.monotonic()<deadline:
    data=read_packet("manifest.json")
    if data is not None: break
    time.sleep(6)
else: raise TimeoutError("Storyboard transfer did not arrive")
count=json.loads(data)["count"]
if not 1<=count<=100: raise ValueError("Invalid package size")
raw=b"".join(read_packet(f"in-{i:02}.txt") for i in range(count))
packet=json.loads(unseal(json.loads(raw),priv,"sample-input-"+RID))
bodies=packet["bodies"]
if len(bodies)!=10: raise ValueError("Exactly ten segments required")
for b in bodies:
    if b["duration_seconds"]!=5 or b["quality"]!="480p" or not b.get("first_frame"): raise ValueError("Unexpected format")
    Draft202012Validator(schema).validate(b)
def render(item):
    i,b=item
    digest=hashlib.sha256(json.dumps(b,sort_keys=True).encode()).hexdigest()
    new=api("POST","/v1/run/"+MODEL,headers={"Idempotency-Key":"episode-revision-silent-track-1204-"+digest[:40]},json=b)
    run=new["id"]
    print("Accepted segment",i,flush=True)
    until=time.monotonic()+2700
    while time.monotonic()<until:
        status=api("GET","/v1/runs/"+run+"/status")["status"]
        if status=="completed":break
        if status in ("failed","canceled","cancelled"): raise RuntimeError("Segment "+str(i)+" "+status)
        time.sleep(10)
    else: raise TimeoutError("Awaiting provider for segment "+str(i))
    v=api("GET","/v1/runs/"+run)
    url=(v.get("video") or {}).get("url") or next(o["file"]["url"] for o in v["outputs"] if o.get("modality")=="video")
    target=Path("/tmp")/("pilot-"+str(i)+".mp4")
    fetch_video(url,target)
    enc=seal(target.read_bytes(),RETURN,"sample-output-"+RID+"-"+str(i))
    raw=json.dumps(enc,separators=(",",":")).encode()
    dest=Path("sealed")
    dest.mkdir(exist_ok=True)
    (dest/f"part-{i:02}.json").write_bytes(raw)
    print("Finished segment",i,flush=True)
with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
    list(ex.map(render,enumerate(bodies,1)))
