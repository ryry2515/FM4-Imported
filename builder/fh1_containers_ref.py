from pathlib import Path
import struct, json, zipfile, math, hashlib
ROOT=Path(__file__).resolve().parents[1]
class STFS:
 def __init__(self,path):
  self.path=Path(path); self.f=self.path.open('rb'); self.h=self.f.read(0xb000)
  assert self.h[:4] in (b'LIVE',b'PIRS',b'CON ')
  self.base=(int.from_bytes(self.h[0x340:0x344],'big')+4095)&~4095
  self.sep=1 if self.h[0x37b]&1 else 2
  n=int.from_bytes(self.h[0x37c:0x37e],'little'); b=int.from_bytes(self.h[0x37e:0x381],'little'); self.entries=[]
  for _ in range(n):
   data=self.block(b)
   for i in range(64):
    e=data[i*64:i*64+64]
    if not e[0]: break
    name=e[:e[40]&63].decode('utf8'); parent=int.from_bytes(e[50:52],'big')
    path=(self.entries[parent]['path']+'/' if parent!=65535 else '')+name
    self.entries.append(dict(path=path,dir=bool(e[40]&128),contiguous=bool(e[40]&64),block=int.from_bytes(e[47:50],'little'),size=int.from_bytes(e[52:56],'big')))
   b=self.next(b)
 def offset(self,b):
  p=b; base=170
  for _ in range(3):
   p+=((b+base)//base)*self.sep
   if b<base:break
   base*=170
  return self.base+p*4096
 def block(self,b):
  self.f.seek(self.offset(b)); r=self.f.read(4096); assert len(r)==4096; return r
 def next(self,b):
  start=b//170*170
  self.f.seek(self.offset(start)-self.sep*4096+(b%170)*24+21)
  return int.from_bytes(self.f.read(3),'big')
 def read(self,e):
  b=e['block']; rem=e['size']; out=[]; seen=set()
  while rem:
   assert b!=0xffffff and b not in seen,(e,b,rem)
   seen.add(b); d=self.block(b)[:rem]; out.append(d); rem-=len(d)
   b=b+1 if e['contiguous'] else self.next(b)
  return b''.join(out)
 def extract(self,out):
  out=Path(out); out.mkdir(parents=True,exist_ok=True)
  for e in self.entries:
   p=out/e['path']; assert p.resolve().is_relative_to(out.resolve())
   if e['dir']:p.mkdir(parents=True,exist_ok=True)
   else:p.parent.mkdir(parents=True,exist_ok=True); p.write_bytes(self.read(e))
class SVOD:
 def __init__(self,path):
  self.path=Path(path); h=self.path.read_bytes(); self.start=int.from_bytes(h[0x395:0x398],'little')*2
  self.files=[p.open('rb') for p in sorted(Path(str(path)+'.data').glob('Data*'))]
  self.shift=2; self.files[0].seek(0x2000); magic=self.files[0].read(36)
  if magic[:20]!=b'MICROSOFT*XBOX*MEDIA':
   self.shift=0; self.files[0].seek(0x12000); magic=self.files[0].read(36)
  assert magic[:20]==b'MICROSOFT*XBOX*MEDIA'
  self.entries=[]; b,n=struct.unpack_from('<II',magic,20); self.walk(b,0,'',set())
 def offset(self,b):
  t=b-self.start+self.shift; assert t>=0; fi,fb=divmod(t,0x14388); l0=fb//0x198+1
  off=fb*2048+(l0+l0//0xa1c4+1)*4096
  if off>=0xa290000: fi+=1; off=off%0xa290000+0x2000
  return fi,off
 def read_at(self,b,n,skip=0):
  out=[]
  while n:
   fi,off=self.offset(b); f=self.files[fi]; f.seek(off+skip); d=f.read(min(2048-skip,n)); assert d; out.append(d); n-=len(d); b+=1; skip=0
  return b''.join(out)
 def walk(self,b,ordinal,parent,seen):
  key=(b,ordinal); assert key not in seen; seen.add(key)
  pos=ordinal*4; data=self.read_at(b+pos//2048,269,pos%2048)
  l,r,db,n,attr,nl=struct.unpack_from('<HHIIBB',data); name=data[14:14+nl].decode('utf8')
  if l:self.walk(b,l,parent,seen)
  path=parent+'/'+name if parent else name; e=dict(path=path,dir=bool(attr&16),size=n,block=db); self.entries.append(e)
  if e['dir'] and n:self.walk(db,0,path,seen)
  if r:self.walk(b,r,parent,seen)
 def read(self,e):return self.read_at(e['block'],e['size'])
if __name__=='__main__':
 z=zipfile.ZipFile(ROOT/'MiataFE_FH6_STFS_v4.zip'); name=z.namelist()[0]; p=ROOT/'reference'/name
 if not p.exists():p.write_bytes(z.read(name))
 for name,path in [('miata',p),('udlc',ROOT/'UDLCv1.2/4D5309C900000729'),('udlc_strings',ROOT/'UDLCv1.2/4D5309C900000732')]:
  pkg=STFS(path); (ROOT/'analysis'/f'{name}_inventory.json').write_text(json.dumps(pkg.entries,indent=2)); pkg.extract(ROOT/'reference'/name); print(name,len(pkg.entries),flush=True)
 for name,title in [('fm4','4D530910'),('fh1','4D5309C9')]:
  path=next(p for p in (ROOT/title/'00007000').iterdir() if p.is_file()); pkg=SVOD(path)
  (ROOT/'analysis'/f'{name}_inventory.json').write_text(json.dumps(pkg.entries,indent=2)); print(name,len(pkg.entries),flush=True)
  for e in pkg.entries:
   if not e['dir'] and ('gamedb' in e['path'].lower() or 'zipmanifest' in e['path'].lower()):
    p=ROOT/'reference'/name/e['path'];p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(pkg.read(e)); print(' extracted',e['path'],e['size'],flush=True)
