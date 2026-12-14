"""Bounded synthetic full-screen DUX-04 evidence. Explicit current endpoint required."""
from __future__ import annotations
import argparse
import hashlib
import json
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path

ROOT=Path(__file__).resolve().parents[3]
ADB='D:/Android/Sdk/platform-tools/adb.exe'
PACKAGE='com.travelpartner.dux04proof'
REMOTE='/sdcard/dux04-proof-window.xml'
parser=argparse.ArgumentParser()
parser.add_argument('--device',required=True)
parser.add_argument('--smoke',action='store_true')
parser.add_argument('--start-case',type=int,default=0,help='Run a documented suffix after an interrupted receipt; never count skipped cases as newly passed')
parser.add_argument('--case-ids',nargs='+',type=int,help='Only explicitly selected regression cases; retain earlier receipts separately')
parser.add_argument('--leave-for-pilot',action='store_true',help='Keep only this proof installed at original font after passing; explicit cleanup required after participant returns')
parser.add_argument('--delay-only',action='store_true',help='Run the selected screen cases and only the delay correction journey')
args=parser.parse_args()
assert re.fullmatch(r'[\w.:-]+',args.device)
folder=ROOT/'.local/dux04-android'/datetime.now(UTC).strftime('run-%Y%m%dT%H%M%SZ')
folder.mkdir(parents=True)
def adb(*command,check=True,binary=False,timeout=30):
    for attempt in range(3):
        result=subprocess.run([ADB,'-s',args.device,*command],capture_output=True,timeout=timeout)
        transient=any(x in result.stderr for x in [b'(10055)',b'daemon not running',b'cannot connect to daemon',b'could not read ok from ADB Server'])
        if not transient or attempt==2: break
        subprocess.run([ADB,'start-server'],capture_output=True,timeout=20)
        subprocess.run([ADB,'connect',args.device],capture_output=True,timeout=15)
        time.sleep(.5)
    if check and result.returncode: raise RuntimeError('ADB '+command[0]+': '+result.stderr.decode(errors='replace').replace(args.device,'[device]'))
    return result.stdout if binary else result.stdout.decode(errors='replace').strip()
def shell(*command,**kw): return adb('shell',*command,**kw)
def foreground():
    for _ in range(4):
        windows=shell('dumpsys','window','windows')
        focus=[line for line in windows.splitlines() if 'mcurrentfocus' in line.lower()]
        if any(PACKAGE in line for line in focus): return
        activity=shell('dumpsys','activity','activities')
        resumed=[line for line in activity.splitlines() if 'resumedactivity' in line.lower()]
        if not focus and any(PACKAGE in line for line in resumed): return
        time.sleep(.3)
    raise AssertionError('Proof is not foreground; no capture of another app')
def dump():
    foreground();shell('uiautomator','dump',REMOTE,timeout=25)
    return ET.fromstring(shell('cat',REMOTE))
def bounds(node): return tuple(map(int,re.findall(r'\d+',node.attrib.get('bounds',''))))
def find(tree,id):
    for node in tree.iter('node'):
        if node.attrib.get('resource-id','').split('/')[-1]==id:
            box=bounds(node)
            if len(box)==4 and box[2]>box[0] and box[3]>box[1]: return node
    return None
def swipe(up=True):
    shell('input','swipe','610','2150' if up else '700','610','700' if up else '2150','200');time.sleep(.15)
def tap(id):
    # A reversible choice can leave the reset/input above the current scroll position.
    if find(dump(),id) is None:
        for _ in range(3):swipe(up=False)
    for _ in range(7):
        tree=dump();node=find(tree,id)
        if node is not None:
            assert node.attrib.get('enabled')=='true','Disabled '+id
            x1,y1,x2,y2=bounds(node);shell('input','tap',str((x1+x2)//2),str((y1+y2)//2));time.sleep(.3);return
        swipe()
    raise AssertionError('Visible native action missing: '+id)

def type_value(id,value):
    tap(id);shell('input','keyevent','123')
    for _ in range(6):shell('input','keyevent','67')
    for character in value:
        shell('input','text',character);time.sleep(.2)
    shell('input','keyevent','4');time.sleep(.4)
def metrics():
    raw=shell('run-as',PACKAGE,'cat','files/dux04-metrics.json')
    return json.loads(raw)
def capture(name):
    tree=dump();(folder/(name+'.xml')).write_bytes(ET.tostring(tree,encoding='utf-8'))
    png=adb('exec-out','screencap','-p',binary=True);assert png.startswith(b'\x89PNG')
    (folder/(name+'.png')).write_bytes(png)
    return tree
def launch(screen,scale='1.0',width='full',appearance='light',state='normal'):
    shell('settings','put','system','font_scale',scale)
    shell('am','force-stop',PACKAGE)
    url=f'travelpartner-dux04-proof://review?screen={screen}&appearance={appearance}&width={width}&state={state}'
    # Quote the whole deep link for Android's remote shell, not just the host argv.
    shell('am','start','-W','-a','android.intent.action.VIEW','-d',"'"+url+"'",'-p',PACKAGE)
    time.sleep(2)
    for _ in range(8):
        try:
            m=metrics()
            if m['screen']==screen and m['appearance']==appearance and abs(m['fontScale']-float(scale))<.02: return m
        except (RuntimeError,json.JSONDecodeError): pass
        time.sleep(.5)
    raise AssertionError('Native state/scale/deep link did not settle')
def inspect(m):
    checked=0
    whitespace_advances=[]
    for id,value in m['observations'].items():
        box=value.get('box');lines=value.get('lines',[])
        if not box: continue
        if value.get('control'): assert box['height']>=47.5 and box['width']>=47.5,(id,'small target',box)
        for line in lines:
            if '-label' in id and ':nav-' in id: assert len(lines)==1,'Navigation word split: '+id
            if line['width']>box['width']+1.1:
                assert line['text'].rstrip()!=line['text'],(id,'non-whitespace line overflow',line,box)
                whitespace_advances.append({'id':id,'line':line,'box':box,'status':'REQUIRES_VISUAL_REVIEW: Android line advance includes trailing whitespace'})
            if not value.get('control'): assert line['y']+line['height']<=box['height']+1.1,(id,'height overflow',line,box)
        checked+=1
    assert checked>=(2 if m['screen']=='locked' else 3),'Missing actual layout evidence'
    nav=[v['box'] for id,v in m['observations'].items() if ':nav-' in id and v.get('control') and 'box' in v]
    if m.get('largeNav') and nav:
        assert len({round(v['x']) for v in nav})==2,'Large navigation did not form its two intended columns'
    m['trailing_whitespace_advance_review']=whitespace_advances
    return checked

subprocess.run([ADB,'connect',args.device],capture_output=True,timeout=15)
assert adb('get-state')=='device'
before={'model':shell('getprop','ro.product.model'),'android':shell('getprop','ro.build.version.release'),'api':shell('getprop','ro.build.version.sdk'),'font_scale':shell('settings','get','system','font_scale'),'size':shell('wm','size'),'density':shell('wm','density'),'production':shell('pm','path','com.travelpartner.mobile',check=False)}
assert not shell('pm','path',PACKAGE,check=False),'Pre-existing proof must not be overwritten'
build=json.loads((ROOT/'.local/dux04-android/latest-build.json').read_text())
apk=Path(build['apk']);assert apk.resolve().is_relative_to((ROOT/'.local/dux04-android').resolve())
assert hashlib.sha256(apk.read_bytes()).hexdigest()==build['sha256'] and build['package']==PACKAGE
report={'before':before,'build_sha256':build['sha256'],'cases':[],'journeys':[],'evidence':'Native synthetic representative screen proof; no participant result or production integration'}
installed=False;passed=False
try:
    assert 'Success' in adb('install',str(apk),timeout=90);installed=True
    cases=[(s,'1.0','full','light','normal') for s in ['overview','compare','schedule','today','shift-preview','conflict']]
    if not args.smoke:
        cases += [(s,'2.0','360','light','normal') for s in ['overview','compare','schedule','shift-preview','conflict']]
        cases += [('schedule','1.45','360','light','normal')]
        cases += [(s,'1.0','full','dark','normal') for s in ['overview','compare','conflict']]
        cases += [('recovery','1.0','full','light','offline'),('conflict','1.0','full','light','offline'),('locked','1.0','full','light','normal')]
        cases += [('recovery','1.0','full','light','conflict'),('pending-change','1.0','full','light','conflict'),('recovery','2.0','360','light','conflict')]
    for index,(screen,scale,width,appearance,state) in enumerate(cases):
        if index<args.start_case: continue
        if args.case_ids is not None and index not in args.case_ids: continue
        launch(screen,scale,width,appearance,state);name=f'{index:02}-{screen}-{scale}-{width}-{appearance}-{state}'
        tree=capture(name+'-top');m=metrics();n=inspect(m)
        assert not screen=='locked' or find(tree,'nav-overview') is None,'Lock exposes navigation'
        if screen=='shift-preview':
            button=find(tree,'apply-shift')
            if button is not None: assert button.attrib.get('enabled')=='false','Unresolved Red enabled'
        for _ in range(3):swipe()
        capture(name+'-bottom')
        report['cases'].append({'case':name,'measurements_checked':n,'metrics':m})
        print('PASS '+name,flush=True)
    if not args.delay_only:
        launch('places');tap('sensoji-row');tap('save-must');m=metrics();assert m['saved'] and not m['scheduled'] and m['pending']
        tap('begin-schedule');m=metrics();assert m['screen']=='schedule' and not m['scheduled']
        tap('save-visit');time.sleep(1);m=metrics();assert m['screen']=='plan' and m['scheduled'] and m['writes']==1 and m['pending']
        capture('journey-place-to-plan');report['journeys'].append({'task':'Save intent is not schedule; validated ordinary visit saves directly once to day','metrics':m})
        tap('next-day');tap('add-place');tap('sensoji-row');m=metrics()
        assert m['screen']=='schedule' and m['day']==2 and m['entry']=='plan','Plan place selection lost its existing day'
        tree=dump();assert find(tree,'day-1') is None,'Plan asks for its selected day again'
        tap('save-visit');time.sleep(1);m=metrics()
        assert m['screen']=='plan' and m['scheduledDay']==2 and m['day']==2,'Plan fast path saved another day'
        capture('journey-plan-direct-place');report['journeys'].append({'task':'Plan day 2 -> categorized picker -> direct time -> validated save without choosing day again or a separate preview page','metrics':m})
    launch('today');tap('shift');type_value('shift-minutes','60');tap('shorten');tap('shorten')
    assert find(dump(),'apply-shift').attrib['enabled']=='false','Undo shortening did not restore unresolved conflict'
    tap('skip-walk');tap('reset-shift');m=metrics()
    assert m['screen']=='shift' and m['delta']=='0' and not m['skipWalk'] and not m['shorten'] and m['writes']==0
    capture('journey-delay-reset');tap('cancel-shift');m=metrics()
    assert m['screen']=='today' and m['writes']==0 and not m['pending'] and not m['shifted']
    report['journeys'].append({'task':'Undo choice, reset stays in editor, Cancel exits without a write','metrics':m})
    tap('shift');type_value('shift-minutes','60');tap('shorten');tap('apply-shift');time.sleep(1);m=metrics()
    assert m['screen']=='today' and m['shifted'] and m['writes']==1 and m['appliedDelta']==60 and m['appliedWalkDuration']==60
    capture('journey-shift');report['journeys'].append({'task':'Save changes commits once, retains museum and returns to Today','metrics':m})
    tap('shift');type_value('shift-minutes','10');tap('reset-shift');tap('cancel-shift');m=metrics()
    assert m['screen']=='today' and m['writes']==1 and m['appliedDelta']==60 and m['appliedWalkDuration']==60 and m['pending']
    tap('shift');tap('skip-walk');m=metrics()
    assert m['screen']=='shift' and not m['walkSkipped'] and m['writes']==1
    tap('apply-shift');time.sleep(1);m=metrics()
    assert m['screen']=='today' and m['walkSkipped'] and m['writes']==2
    capture('journey-skip');report['journeys'].append({'task':'Reset preserves earlier saved shift; Skip stays a draft until one Save','metrics':m})
    if not args.delay_only:
        launch('conflict',state='conflict');tap('keep-draft');m=metrics();assert m['screen']=='plan' and m['conflict'] and m['pending']
        report['journeys'].append({'task':'Keep draft preserves conflict and pending','metrics':m})
        launch('schedule');tap('start-time');tree=dump();field=find(tree,'start-time');assert field is not None and field.attrib.get('focused')=='true','Text field did not receive native focus'
        shell('input','keyevent','123')
        for _ in range(5):shell('input','keyevent','67')
        # Pace individual native input commands; retain the earlier rapid-injection
        # failure as separate evidence rather than treating a different string as 25:00.
        for character in '25:00':
            shell('input','text',character);time.sleep(.2)
        shell('input','keyevent','4');time.sleep(.5)
        typed=metrics();report['native_input_before_submit']={k:typed[k] for k in ['screen','start','error','writes']}
        capture('journey-native-input-before-submit')
        assert typed['start']=='25:00','Native input injection did not produce the intended invalid time: '+repr(typed['start'])
        tap('save-visit');time.sleep(.5);m=metrics()
        report['native_input_after_submit']={k:m[k] for k in ['screen','start','error','writes']}
        assert m['start']=='25:00' and m['error'] and m['screen']=='schedule','Native error lost typed value or accepted invalid time: '+repr(report['native_input_after_submit'])
        capture('journey-native-input-error');report['journeys'].append({'task':'Actual native typing retains invalid value and correction error','metrics':m})
        launch('overview');capture('keyboard-before')
        focused=None
        for _ in range(8):
            shell('input','keyevent','61');time.sleep(.2);tree=dump()
            for item in tree.iter('node'):
                id=item.attrib.get('resource-id','').split('/')[-1]
                if item.attrib.get('focused')=='true' and id in ['back','continue-plan','ideas-row','sync-line']:
                    focused=id;break
            if focused:break
        assert focused,'Native Tab did not reach a named action'
        capture('keyboard-focused');shell('input','keyevent','66');time.sleep(.5);m=metrics()
        assert m['screen']=={'back':'trips','continue-plan':'plan','ideas-row':'ideas','sync-line':'recovery'}[focused],'Focused Enter did not follow the observed action'
        report['journeys'].append({'task':'Native Tab and Enter on a named generic/primary action','focused_id':focused,'metrics':m,'visual_focus':'REQUIRES_RASTER_REVIEW'})
    report['status']='PASS';passed=True
except Exception as exc:
    report['status']='FAILED';report['error']=str(exc).replace(args.device,'[device]');print(report['error'],flush=True);raise
finally:
    cleanup=[]
    for command in [('settings','put','system','font_scale',before['font_scale']),('rm','-f',REMOTE)]:
        try:shell(*command)
        except Exception:cleanup.append(' '.join(command[:2]))
    if installed and not(args.leave_for_pilot and passed):
        try:adb('uninstall',PACKAGE,timeout=30)
        except Exception:cleanup.append('uninstall')
    elif installed and passed:
        launch('overview',before['font_scale']);report['pilot']='Installed and foreground for owner pilot; cleanup still required'
    report['after']={'font_scale':shell('settings','get','system','font_scale'),'size':shell('wm','size'),'density':shell('wm','density'),'proof_installed':bool(shell('pm','path',PACKAGE,check=False)),'production_unchanged':shell('pm','path','com.travelpartner.mobile',check=False)==before['production'],'cleanup_errors':cleanup}
    (folder/'results.json').write_text(json.dumps(report,indent=2))
    print('DUX04_REPORT '+str(folder/'results.json'),flush=True)
    assert report['after']['font_scale']==before['font_scale'] and not cleanup,'Cleanup incomplete'
