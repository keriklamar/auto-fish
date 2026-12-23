"""Assemble a DD episode from a blank project and numbered day sequences.
Usage: python build_dd.py 112 103=22.09 121=25.09 124=25.09
Never overwrites a project. Template-specific block IDs. Frame rate 25 fps.
"""
import base64, itertools, uuid, pathlib, copy
from copy import deepcopy
import gzip,xml.etree.ElementTree as ET,os,collections,glob,math,sys,re
base=os.path.join(os.environ.get('AF_DD_ROOT') or 'D:/Dovai_Dogovorimsya','')
output=pathlib.Path(os.environ.get('AF_DD_DEST') or os.path.join(base,'!Programs'))
zoom_enabled=os.environ.get('AF_DD_ZOOM')!='0'
music_enabled=os.environ.get('AF_DD_MUSIC')!='0'
covers_enabled=os.environ.get('AF_DD_COVERS')!='0'
def path(n):
 if n=='Болванка' and os.environ.get('AF_DD_TEMPLATE'):
  return os.environ['AF_DD_TEMPLATE']
 for folder in (['DD_DAY/',''] if '.' in n else ['!Programs/']):
  f=base+folder+f'DD_{n}/DD_{n}.prproj'
  if os.path.isfile(f):return f
 raise FileNotFoundError('Не найден проект DD_'+n+' в '+base)
F=10160640000
def tc(f):return '%02d:%02d:%02d'%(f//1500,f//25%60,f%25)
def show(i,n=700):print(ET.tostring(i,encoding='unicode')[:n])
class Project:
 def __init__(self,n):
  self.path=path(n)
  self.p=ET.parse(gzip.open(self.path)).getroot()
  self.d={i.get('ObjectID',i.get('ObjectUID')):i for i in self.p}
  self.seq={s.findtext('Name'):s for s in self.p.findall('Sequence')}
 def ref(self,r):return self.d[r.get('ObjectRef',r.get('ObjectURef'))]
 def tracks(self,s):
  for k,ref in enumerate(self.seq[s].findall('TrackGroups/TrackGroup/Second')[:2]):
   for tr in self.ref(ref).findall('TrackGroup/Tracks/Track'):
    yield 'VA'[k]+str(int(tr.get('Index'))+1),self.ref(tr)
 def items(self,t,sub='ClipItems'):
  return [self.ref(r) for r in t.findall('ClipTrack/'+sub+'/TrackItems/TrackItem')]
 def clips(self,s):
  return {k:[C(self,i,k) for i in self.items(t)] for k,t in self.tracks(s)}
class C:
 def __init__(self,p,i,k):
  self.p,self.i,self.k=p,i,k
  self.id=i.get('ObjectID')
  self.c=i.find('ClipTrackItem')
  self.s=p.ref(self.c.find('SubClip'))
  self.clip=p.ref(self.s.find('Clip')).find('Clip')
  self.n=self.s.findtext('Name','')
  self.a,self.b,self.h=[round(int(el.findtext(tag,'0'))/F) for el,tag in [(self.c,'TrackItem/Start'),(self.c,'TrackItem/End'),(self.clip,'InPoint')]]
 def __repr__(self):return f'{self.id} {tc(self.a)} +{self.b-self.a} @{self.h} {self.n}'

def oid(e):return e.get('ObjectID',e.get('ObjectUID'))
def refs(e):return [z.get('ObjectRef',z.get('ObjectURef')) for z in e.iter() if z.get('ObjectRef') or z.get('ObjectURef')]
def closure(p,roots):
 todo=list(roots);seen=set()
 while todo:
  id=todo.pop()
  if id in seen:continue
  seen.add(id);todo.extend(refs(p.d[id]))
 return seen
def title(el):return el.findtext('ProjectItem/Name',el.findtext('Name'))
def cp(p,n):return next(z for z in p.p.findall('ClipProjectItem') if title(z)==n)

# Two serialized Premiere effect presets only, with no timeline or media.
fx={oid(e):e for e in ET.fromstring(gzip.decompress(base64.b64decode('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')))}
if not __debug__:raise RuntimeError('Assertions required')
dry_run='--dry-run' in sys.argv
if dry_run:sys.argv.remove('--dry-run')
number=sys.argv[1]
assert number.isdigit()
inputs=dict(a.split('=') for a in sys.argv[2:])
nums=sorted(inputs,key=int)
assert 3<=len(nums)<=4 and all(n.isdigit() for n in nums)
name='DD_'+number
dest=output/name/(name+'.prproj')
if not dry_run and dest.exists():raise FileExistsError('Проект уже существует. Выбери другую папку.')
B=Project('Болванка')
s=B.seq['DD_Болванка']
tracks=dict(B.tracks('DD_Болванка'))
orig={c.id:c for v in B.clips('DD_Болванка').values() for c in v}
for z in B.p.iter('Name'):
 if z.text=='DD_Болванка':z.text=name
B.seq[name]=s
B.d['1'].find('.//project.settings.lastknowngoodprojectpath').text='\\\\?\\'+str(dest)
items=B.p.find('RootProjectItem/ProjectItemContainer/Items')
ids=itertools.count(1+max(int(i) for i in B.d if i and i.isdigit()))
def register(x,j):
 x.set('ObjectID' if j.isdigit() else 'ObjectUID',j)
 B.d[j]=x;B.p.append(x)
def new():return str(next(ids))
def guid():return str(uuid.uuid4())
def ingest(p,names):
 masters=[z for z in p.p.findall('MasterClip') if z.findtext('Name') in names]
 roots=[oid(z) for z in masters]
 needed=closure(p,roots)
 assert all(oid(p.seq[n]) in needed for n in names)
 bins=[z for z in p.p.findall('ClipProjectItem') if z.find('MasterClip').get('ObjectURef') in needed]
 needed=closure(p,roots+[oid(z) for z in bins])
 remap={j:new() if j.isdigit() else (guid() if j in B.d else j) for j in sorted(needed)}
 for el in p.p:
  if oid(el) not in needed:continue
  x=deepcopy(el)
  for z in x.iter():
   for attr in ('ObjectRef','ObjectURef'):
    if z.get(attr):z.set(attr,remap[z.get(attr)])
  register(x,remap[oid(el)])
  if x.tag=='Sequence':B.seq[x.findtext('Name')]=x
 for z in bins:
  x=B.d[remap[oid(z)]]
  m=p.ref(z.find('MasterClip')).findtext('Name')
  if m in names:x.find('ProjectItem/Name').text=m
  ET.SubElement(items,'Item',Index=str(len(items)),ObjectURef=oid(x))
 for n in names:assert oid(B.seq[n])==remap[oid(p.seq[n])]
projects={d:Project(d) for d in dict.fromkeys(inputs[n] for n in nums)}
for n in nums:
 if n not in projects[inputs[n]].seq:raise ValueError('Нет секвенции '+n+' в DD_'+inputs[n])
for d,p in projects.items():ingest(p,[n for n in nums if inputs[n]==d])
def clone(j,memo=None,table=None):
 if memo is None:memo={}
 if table is None:table=B.d
 if j in memo:return memo[j]
 x=deepcopy(table[j]);key=new();memo[j]=key;register(x,key)
 for z in x.iter():
  if z.tag in ('ClipID','ID') and z.text and len(z.text)==36:z.text=guid()
  if z.get('ObjectRef') and z.tag not in ('Source','Markers','Content'):
   z.set('ObjectRef',clone(z.get('ObjectRef'),memo,table))
 return key
def put(x,k,v):
 z=x.find(k)
 if z is None:z=ET.SubElement(x,k)
 z.text=str(v)
def effect(c,zoom):
 chain=clone('11889' if zoom else '9187',table=fx)
 owner=c.c.find('ComponentOwner/Components')
 assert not B.ref(owner).findall('.//Component[@ObjectRef]'),c
 owner.set('ObjectRef',chain)
 par=next(B.d[j] for j in closure(B,[chain]) if B.d[j].findtext('Name')=='Scale')
 if not zoom:
  assert float(par.findtext('StartKeyframe').split(',')[1])==91
  return
 a=int(c.clip.findtext('InPoint','0'))
 put(par,'Keyframes',f'{a},100.,0,0,0,0.16666666666666666,1,0.16666666666666666;{a+250*F},110.,0,0,1,0.16666666666666666,0,0.16666666666666666;')
 put(par,'CurrentValue',110)
out=collections.defaultdict(list);trans=collections.defaultdict(dict)
groups=s.find('PersistentGroupContainer/Groups');groups[:]=[]
def place(c,start,dur=None,offset=0):
 t=c.c.find('TrackItem')
 dur=c.b-c.a if dur is None else dur
 assert dur>0
 put(t,'Start',start*F);put(t,'End',(start+dur)*F)
 if offset or dur!=c.b-c.a:
  h=int(c.clip.findtext('InPoint','0'))+offset*F
  put(c.clip,'InPoint',h);put(c.clip,'OutPoint',h+dur*F)
 out[c.k].append(c.id)
 for tag,delta in [('HeadTransition',start-c.a),('TailTransition',start+dur-c.b)]:
  z=c.c.find(tag)
  if z==None:continue
  tr=B.ref(z);j=oid(tr)
  if j in trans[c.k]:
   assert trans[c.k][j]==delta,(j,delta,trans[c.k][j])
   continue
  trans[c.k][j]=delta
  tt=tr.find('TransitionTrackItem/TrackItem')
  for key in ['Start','End']:put(tt,key,int(tt.findtext(key,'0'))+delta*F)
def block(g,memo):
 key=clone(str(g),memo)
 ET.SubElement(groups,'Group',Index=str(len(groups)),ObjectRef=key)
def tile(j,delta=0,k=None,start=None,dur=None,offset=0,muted=None):
 j=str(j);ref=orig[j];c=C(B,B.d[clone(j,memo)],k or ref.k)
 if muted!=None:
  if c.c.find('IsMuted')!=None:c.c.remove(c.c.find('IsMuted'))
  if muted:put(c.c,'IsMuted','true')
 place(c,ref.a+delta if start==None else start,dur,offset)
 return c
def copycut(src,start,k=None,dur=None,offset=0,fxname=None):
 c=C(B,B.d[clone(src.id)],k or src.k)
 place(c,start,dur,offset)
 if fxname:effect(c,fxname=='zoom')
def cam(c):return c.clip.findtext('SelectedTrackIndex','')
def covers(plans,a,b,which,edge):
 if not covers_enabled:return []
 if b<=a:return []
 count=max(1,round((b-a)/44))
 bounds=[a+round(i*(b-a)/count) for i in range(count+1)]
 jobs=[];last=edge
 order=list(range(count))
 if which==0:order.reverse()
 for i in order:
  duration=bounds[i+1]-bounds[i]
  target=(which+(i+.5)/count)/2 if which<2 else (i+.5)/count
  pool=[(idx,c) for idx,c in enumerate(plans) if c.b-c.a>duration+(36 if i in (0,count-1) else 5) and c.c.findtext('IsMuted')!='true' and c.id not in used]
  if not pool:raise ValueError('Not enough edited shots')
  idx,c=min(pool,key=lambda p:(cam(p[1])==last,abs(p[0]/len(plans)-target)))
  used.add(c.id);last=cam(c)
  jobs.append((c,bounds[i],duration,(c.b-c.a-duration)//2))
 return jobs
cases=[];pos=351;gaps=[];origins={}
for n in nums:
 d=B.clips(n);a=d['A1'];vo=lambda c:c.n==a[0].n
 origins[n]=a[0].a
 if origins[n]:
  for v in d.values():
   for c in v:
    c.a-=origins[n];c.b-=origins[n]
    if c.a<0:raise ValueError('До начитки дела '+n+' есть материал')
 assert vo(a[-1])
 j=len(a)-1
 while j and vo(a[j-1]):j-=1
 if a[j].a-a[j-1].b<50:
  while j and not vo(a[j-1]):j-=1
  while j and vo(a[j-1]):j-=1
 assert j>0
 cut=a[j].a;med=next(c.a for c in a if not vo(c))
 top=max((k for k,v in d.items() if k.startswith('V') and v),key=lambda k:int(k[1:]))
 body=[c for c in d[top] if c.a<cut]
 length=max(c.b for v in d.values() for c in v if c.a<cut)
 assert length<=cut and body[0].a==0
 tail=[c for v in d.values()for c in v if c.a>=cut]
 dur=max(c.b for c in tail)-cut
 live=[c for c in d[top] if c.a>=cut];used=set()
 if live:
  shots=covers(body,0,live[0].a-cut,0,cam(live[0]))+covers(body,live[-1].b-cut,dur,1,cam(live[-1]))
 else:shots=covers(body,0,dur,2,None)
 if cases:gaps.append(pos);pos+=36
 cases.append((n,d,top,cut,length,med,tail,dur,shots,pos))
 print(n,'body',length,'VO',med,'live',len(live),'covers',len(shots),'promo',dur)
 pos+=dur
def promo(case,at):
 n,d,top,cut,length,med,tail,dur,shots,_=case
 for c in tail:copycut(c,at+c.a-cut,fxname='frame' if c.k.startswith('V') else None)
 for c,t,w,head in shots:copycut(c,at+t,'V1',w,head,'frame')
for case in cases:promo(case,case[-1])
memo={}
block(338,memo);block(339,memo)
tile(395);tile(396);tile(397,k='A1');tile(399,dur=pos-310);tile(400)
for i,gap in enumerate(gaps):
 if i>1:memo.pop('595',None)
 tile(401 if not i else 595,start=gap-16)
music=tile(398,dur=pos-50-302)
tile(402,start=pos-50,dur=50)
tile(403,start=pos,dur=125,offset=5)
tile(404,start=pos);tile(405,start=pos+56,k='A1')
keys=[(0,.542)]
for gap in gaps:
 keys.extend([(gap-312,.542),(gap-292,.666667),(gap+26-302,.666667),(gap+46-302,.542)])
keys.append((pos-352,.542))
chain=B.ref(music.c.find('ComponentOwner/Components'))
for j in closure(B,[oid(chain)]):
 x=B.d[j]
 if x.findtext('Keyframes'):
  put(x,'Keyframes',''.join(f'{t*F},{val},0,0,0,0.16666666666666666,0,0.16666666666666666;'for t,val in keys))

start=pos+105;report=[]
for i,case in enumerate(cases):
 n,d,top,cut,length,med,tail,dur,shots,begin=case
 memo={}
 count=0
 for k,v in d.items():
  for m,c in enumerate(v):
   if c.a>=cut:continue
   copycut(c,start+c.a,fxname='zoom' if zoom_enabled and k==top and m<6 else None)
   count+=1
 first=612+2*(i%2);join=start+med-[166,150][i%2]
 if music_enabled:
  if join<=start:raise ValueError('Слишком короткая начитка дела '+n)
  tile(first,start=start,dur=join-start);tile(first+1,start=join)
 anchor=start+length+47
 report.append((n,start,start+med,start+length,anchor,count))
 print(n,*(tc(x)for x in report[-1][1:5]),count)
 block(340,memo);block(341,memo)
 for j in range(406,411):
  tile(j,anchor-3554,muted=j>=409,dur=82 if j==407 else None)
 if i==len(cases)-1:
  block(344,memo)
  for j in range(423,436):tile(j,anchor-5773,k='V8' if orig[str(j)].k=='V9' else None)
  break
 nextcase=cases[i+1];span=nextcase[7]
 promo(nextcase,anchor)
 block(342,memo);block(343,memo)
 tile(411,start=anchor,dur=span+70)
 lead=tile(412,start=anchor,dur=span-248)
 ad=anchor+span
 last=tile(413,ad-4877)
 fade=clone('505')
 tr=B.d[fade].find('TransitionTrackItem/TrackItem')
 delta=ad-248-2781
 for z in ('Start','End'):put(tr,z,int(tr.findtext(z))+delta*F)
 trans['A8'][fade]=delta
 ET.SubElement(lead.c,'TailTransition',ObjectRef=fade)
 last.c.insert(list(last.c).index(last.c.find('TailTransition')),ET.Element('HeadTransition',ObjectRef=fade))
 for j in range(414,423):tile(j,ad-4877)
 start=ad+330
for k,t in tracks.items():
 for tag,arr in [('ClipItems',out[k]),('TransitionItems',trans[k])]:
  parent=t.find('ClipTrack/'+tag)
  lst=parent.find('TrackItems')
  if lst!=None:parent.remove(lst)
  if not arr:continue
  lst=ET.Element('TrackItems',Version='1');parent.insert(0,lst)
  for m,j in enumerate(sorted(arr,key=lambda j:int(B.d[j].findtext('.//TrackItem/Start','0')))):
   ET.SubElement(lst,'TrackItem',Index=str(m),ObjectRef=j)
B.d['2']=ET.Element('dummy')
keep=closure(B,['1'])
B.p[:]=[x for x in B.p if not oid(x) or oid(x) in keep]
assert all(j in keep for arr in out.values()for j in arr)
missing=set()
for node in B.p:
 for key in ('FilePath','ActualMediaFilePath'):
  for e in node.iter(key):
   if not e.text or not os.path.isabs(e.text):continue
   old=e.text.removeprefix('\\\\?\\')
   if not os.path.isfile(old):
    for drive in 'LHJIDEF':
     if os.path.isfile(drive+old[1:]):
      e.text=e.text.replace(old,drive+old[1:])
      break
    else:missing.add(old)
 for e in node.iter('RelativePath'):
  other=node.find('.//FilePath')
  if other!=None and os.path.isabs(other.text):
   try:e.text=os.path.relpath(other.text,dest.parent)
   except ValueError:e.text=other.text
print('Offline',sorted(missing))
result=B.clips(name)
def sig(c,offset=0):
 return (c.a-offset,c.b-offset,c.n,c.h,c.c.findtext('IsMuted'),cam(c),c.clip.findtext('OutPoint'))
for k,v in result.items():
 for c,d in zip(v,v[1:]):assert c.b<=d.a,(k,c,d)
 for c in v:
  for tag,t in [('HeadTransition',c.a),('TailTransition',c.b)]:
   z=c.c.find(tag)
   if z!=None:
    tt=B.ref(z).find('.//TrackItem')
    assert int(tt.findtext('Start','0'))<=t*F<=int(tt.findtext('End')),(k,c)
for idx,(n,start,med,stop,anchor,count) in enumerate(report):
 src=projects[inputs[n]].clips(n)
 for k,v in src.items():
  assert [sig(c,origins[n]) for c in v if c.a-origins[n]<stop-start]==[sig(c,start) for c in result[k] if start<=c.a<stop],(n,k)
 for k in (('A9','A1') if music_enabled else ('A1',)):assert any(c.a==start for c in result[k])
 assert any(c.b==anchor for c in result['A9'])
 if idx:
  prev=report[idx-1][4];begin=cases[idx][-1];span=cases[idx][7]
  for k in ('A1','V8','A8'):assert any(c.a==prev for c in result[k])
  for k in ('V1','V2','V3','V4','V5','V6','V7','A1','A2','A3','A4'):
   assert [sig(c,prev) for c in result[k] if prev<=c.a<prev+span]==[sig(c,begin) for c in result[k] if begin<=c.a<begin+span],(n,k)
  assert any(c.a==prev+span and c.b==start for c in result['A1'])
# Extend only the picture under the graphics; leave all speech and source sync intact.
def extend_picture(c,left,right):
 assert c.k.startswith('V') and left<=c.a<c.b<=right and c.c.findtext('IsMuted')!='true'
 t=c.c.find('TrackItem')
 head=int(c.clip.findtext('InPoint','0'))-(c.a-left)*F
 assert head>=0,(c,'insufficient preroll')
 put(t,'Start',left*F);put(t,'End',right*F)
 put(c.clip,'InPoint',head)
 put(c.clip,'OutPoint',int(c.clip.findtext('OutPoint'))+(right-c.b)*F)
def fade_start(end):
 tr=next(B.d[j] for j in trans['V9'] if int(B.d[j].findtext('.//TrackItem/End'))==end*F)
 return int(tr.findtext('.//TrackItem/Start'))//F
def picture_at(k,t):
 return next(c for c in result[k] if c.a==t)
centres=[]
for gap in (gaps if covers_enabled else []):
 wipe=next(c for c in result['V9'] if c.a<=gap<c.b)
 centre=(wipe.a+wipe.b)//2
 prev=next(c for c in result['V1'] if c.b==gap)
 following=picture_at('V1',gap+36)
 extend_picture(prev,prev.a,centre)
 extend_picture(following,centre,following.b)
 centres.append(centre)
 print('Wipe',tc(centre))
if covers_enabled:
 first=picture_at('V1',cases[0][-1])
 extend_picture(first,fade_start(orig['400'].b),first.b)
leads=[]
for case,entry in zip(cases,report):
 start=entry[1];k=case[2]
 overlay=next(c for c in result['V9'] if c.a<=start<c.b)
 left=min(start,fade_start(overlay.b))
 clip=picture_at(k,start)
 extend_picture(clip,left,clip.b)
 leads.append((k,left,start))
 print('Picture',tc(left),'VO',tc(start))
result=B.clips(name)
for centre in centres:
 assert any(c.b==centre for c in result['V1'])
 assert picture_at('V1',centre).h>=0
for k,left,start in leads:
 assert picture_at(k,left).b>start and picture_at('A1',start)
for k,v in result.items():
 assert all(c.b<=d.a for c,d in zip(v,v[1:])),k
print('Total',sum(map(len,result.values())),tc(max(c.b for v in result.values()for c in v)))
# Premiere stores a shared binary payload only on the first occurrence.
# Imported subgraphs may omit that occurrence or change serialization order.
def restore_payloads(root, sources):
 payloads={}
 for source in sources:
  for z in source.iter():
   key=z.get('BinaryHash')
   if key and z.text and z.text.strip():
    payloads[key]=z.text
 written=set()
 for z in root.iter():
  key=z.get('BinaryHash')
  if not key:continue
  if key not in payloads:raise ValueError(('Missing binary data',z.tag,key))
  z.text=None if key in written else payloads[key]
  written.add(key)
restore_payloads(B.p,[ET.parse(gzip.open(B.path)).getroot(),*(p.p for p in projects.values()),B.p])
for t in B.p.iter('TrackItem'):
 if t.find('Start')!=None and t.find('End')!=None:
  start_node=t.find('Start')
  t.remove(start_node)
  t.insert(list(t).index(t.find('End')),start_node)
# Distinguish successive builds even if Premiere still has a previous cut open.
old_main=oid(s)
main_uid=guid()
project_uid=guid()
B.d['1'].find('.//MZ.Project.GUID').text=project_uid
for node in B.p.iter():
 if node.get('ObjectURef')==old_main:node.set('ObjectURef',main_uid)
 if node.text==old_main:node.text=main_uid
s.set('ObjectUID',main_uid)
B.d[main_uid]=B.d.pop(old_main)
raw=b'<?xml version="1.0" encoding="UTF-8" ?>\n'+ET.tostring(B.p,encoding='utf-8').replace(b'\r',b'&#13;')
data=gzip.compress(raw,compresslevel=5)
def verify(blob):
 root=ET.fromstring(gzip.decompress(blob))
 seen=set()
 for z in root.iter():
  key=z.get('BinaryHash')
  if key:
   assert (key in seen) or (z.text and z.text.strip()),(z.tag,key)
   seen.add(key)
 table={oid(x):x for x in root}
 assert len(table)==len(root)
 assert not {j for x in root for j in refs(x) if j not in table and j!='2'}
 assert all(oid(B.seq[n]) in table for n in nums)
 # Read the actual saved timeline back, including every clip of each promo.
 saved=Project.__new__(Project)
 saved.p=root
 saved.d=table
 saved.seq={name:table[main_uid]}
 assert table['1'].findtext('.//MZ.Project.GUID')==project_uid
 timeline=saved.clips(name)
 for k,v in result.items():
  assert [sig(c) for c in timeline[k]]==[sig(c) for c in v],k
 for case,entry in zip(cases,report):
  n,_,top,cut,_,_,_,span,_,begin=case
  _,start,_,end,_,_=entry
  source=projects[inputs[n]].clips(n)
  speech=[sig(c,cut+origins[n]) for c in source['A1'] if c.a>=cut+origins[n]]
  actual=[sig(c,begin) for c in timeline['A1'] if begin<=c.a<begin+span]
  assert speech and actual==speech,('promo',n)
  shots=[c for c in timeline[top] if c.b>start and c.a<end]
  assert shots and len(shots)==sum(c.a<cut+origins[n] for c in source[top]),('body',n)
verify(data)
if not dry_run:
 import tempfile
 dest.parent.mkdir(parents=True,exist_ok=True)
 with tempfile.NamedTemporaryFile(dir=dest.parent,delete=False,suffix='.part') as f:
  pending=pathlib.Path(f.name)
  f.write(data)
 try:
  verify(pending.read_bytes())
  # On Windows rename fails if the destination appeared during the build.
  pending.rename(dest)
 finally:
  pending.unlink(missing_ok=True)
import json
print(json.dumps(dict(path=str(dest),offline=sorted(missing),dry=dry_run),ensure_ascii=False))
