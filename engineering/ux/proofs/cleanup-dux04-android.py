"""Remove only the explicitly identified temporary DUX-04 proof after owner pilot."""
import argparse
import json
import re
import subprocess
from pathlib import Path

ROOT=Path(__file__).resolve().parents[3]
parser=argparse.ArgumentParser()
parser.add_argument('--device',required=True)
parser.add_argument('--report',required=True,type=Path)
args=parser.parse_args()
assert re.fullmatch(r'[\w.:-]+',args.device)
report_path=args.report.resolve()
assert report_path.is_relative_to((ROOT/'.local/dux04-android').resolve()) and report_path.name=='results.json'
report=json.loads(report_path.read_text())
package='com.travelpartner.dux04proof'
def adb(*command,check=True):
    result=subprocess.run(['D:/Android/Sdk/platform-tools/adb.exe','-s',args.device,*command],capture_output=True,timeout=35)
    if check and result.returncode: raise RuntimeError('Proof cleanup command failed: '+command[0])
    return result.stdout.decode(errors='replace').strip()
def shell(*command,**kw):return adb('shell',*command,**kw)
assert adb('get-state')=='device'
original=report['before']['font_scale']
shell('settings','put','system','font_scale',original)
shell('rm','-f','/sdcard/dux04-proof-window.xml')
if shell('pm','path',package,check=False):assert 'Success' in adb('uninstall',package)
after={'font_scale':shell('settings','get','system','font_scale'),'size':shell('wm','size'),'density':shell('wm','density'),'proof_installed':bool(shell('pm','path',package,check=False)),'production_unchanged':shell('pm','path','com.travelpartner.mobile',check=False)==report['before']['production']}
assert after['font_scale']==original and after['size']==report['before']['size'] and after['density']==report['before']['density'] and not after['proof_installed'] and after['production_unchanged']
(report_path.parent/'pilot-cleanup.json').write_text(json.dumps(after,indent=2))
print(json.dumps(after,indent=2))
