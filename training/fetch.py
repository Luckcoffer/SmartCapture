from pathlib import Path
import json,hashlib,requests
for row in json.loads(Path(__file__).with_name('sources.json').read_text()):
    dst=Path(row['local'])
    if dst.is_absolute() or '..' in dst.parts or dst.parts[:2]!=('tmp','grocery'):
        raise ValueError(dst)
    if dst.exists():
        buf=dst.read_bytes()
    else:
        response=requests.get('https://raw.githubusercontent.com/marcusklasson/GroceryStoreDataset/master/'+row['path'],timeout=30)
        response.raise_for_status()
        buf=response.content
    if hashlib.sha1(b'blob %d\0'%len(buf)+buf).hexdigest()!=row['blob']:
        raise ValueError('Dataset differs: '+str(dst))
    if not dst.exists():
        dst.parent.mkdir(parents=True,exist_ok=True)
        dst.write_bytes(buf)
print('Verified dataset')
