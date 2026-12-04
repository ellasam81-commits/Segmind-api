import json
import os
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from pathlib import Path
run = Path('protoface/flower/diagnostic-id').read_text().strip()
if not re.fullmatch(r'run_[A-Za-z0-9]+',run):
    raise ValueError('Invalid run identifier')
for suffix in ('/status',''):
    req = Request('https://api.protoface.com/v1/runs/'+run+suffix,headers={'Authorization':'Bearer '+os.environ['PROTOFACE_API_KEY']})
    try:
        with urlopen(req,timeout=45) as res:
            obj = json.load(res)
    except HTTPError as exc:
        print('Lookup status:',exc.code);continue
    print('Response fields:',list(obj))
    keys = ('status','error','error_code','failure_reason','failure','credits','refunded_credits')
    for k in keys:
        if k in obj:
            val=re.sub(r'https?://\S+|data:\S+', '[media]',str(obj[k]))
            print('Run diagnostic:',k,val[:450])
