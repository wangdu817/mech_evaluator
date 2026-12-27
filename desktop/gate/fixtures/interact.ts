import {spawnSync} from 'node:child_process';
import {fileURLToPath} from 'node:url';
import {resolve} from 'node:path';

/** Native input fixture. The companion driver records only diagnostic samples unless a composed-frame trace is independently available. */
const [stage,pid,layer,dataset,rounds='105']=process.argv.slice(2);
if(!stage||!/^E:\\ptwork\\runs\\t085-[a-z0-9-]+$/i.test(resolve(stage))||!pid||!/^\d+$/.test(pid)||
    !layer||!['169','10000'].includes(dataset??'')||!/^\d+$/.test(rounds)){
  throw Error('Usage: node --experimental-strip-types interact.ts E:\\ptwork\\runs\\t085-N PID LAYER 169|10000 [ROUNDS]');
}
const script=fileURLToPath(new URL('./interact-native.ps1',import.meta.url));
const outcome=spawnSync('powershell.exe',['-NoProfile','-ExecutionPolicy','Bypass','-File',script,
  '-Stage',stage,'-HostPid',pid,'-Layer',layer,'-Dataset',dataset,'-Rounds',rounds],{stdio:'inherit',
  env:{...process.env,TEMP:stage+'\\temp',TMP:stage+'\\temp'}});
if(outcome.error)throw outcome.error;
process.exit(outcome.status??1);
