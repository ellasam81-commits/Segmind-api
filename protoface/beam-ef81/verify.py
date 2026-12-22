import json, os, datetime, urllib.request, urllib.error
from pathlib import Path
from submit import pack
recipient = "-----BEGIN PUBLIC KEY-----\nMIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAtaywfMP7AHVysnqMpfrN\nsa3w1Z4K+yENoVXh1ymP3MJne2vGlyB8mnXwusLs3xnrXgy1WGAiwD3kEbuWXxK2\nV87vI23JA1M/6cMUpGjABDbvMp7NUKvWWSqRJ+AwgVgxlAnNQAVmaP75fUxrQmxg\nSJT3I63QVU+Dl16SxHHL+GQp+gcIAIwHSQkahs/hBL9p4vfH4HVs7Qwk3Bj9ctwo\n/fuzjLNVeXcVmHZf6mxLTvfrEfjKDDQWOnGDy9JnWH0J83N6SWvdUoGmp41YDJ3M\nSSEZ+2cys05yhne0+oSEKkjtvlI4YjWD67NNzqlvjxpgzPNG72a4bWvHdlFzEzhA\n7zBKAfrrLGD+ptBiPpFBwEzYSpJldWZzoEr0gnL1PKMh9KqMAyu5c1tlvfhLd4bO\nSV1Yf2sdG+JoQCduN3kU5ViDBJiySjxqtLDSPxmGEdxuUMsS6q/M5XU2K1sVDtDJ\nOJXA+Z/EEffcw7RK55oI8cc0WM4h45abPIDULfYDjoFLAgMBAAE=\n-----END PUBLIC KEY-----".encode()
def get(route):
    r=urllib.request.Request('https://api.protoface.com/v1/'+route,headers={'Authorization':'Bearer '+os.environ['PROTOFACE_API_KEY']})
    try:
        with urllib.request.urlopen(r,timeout=25) as f:return json.load(f)
    except urllib.error.HTTPError as e:return {'http_status':e.code}
now=datetime.datetime.now(datetime.timezone.utc)
a=(now-datetime.timedelta(minutes=10)).strftime('%Y-%m-%dT%H:%M:%SZ')
b=now.strftime('%Y-%m-%dT%H:%M:%SZ')
q=get('billing/quota')
u=get('usage?period_start='+a+'&period_end='+b)
result={'credits':q.get('balance_credits'),'charges':u.get('credits_charged'),'start':a,'end':b,'http_status':u.get('http_status'),'fields':list(q.keys()),'status':{k:v for k,v in q.items() if isinstance(v,(bool,int,float)) or k in ['plan','billing_status','status','subscription_status'] and isinstance(v,str)}}
Path('check.box').write_bytes(pack(recipient,json.dumps(result).encode(),'read-only'.encode().decode()))
