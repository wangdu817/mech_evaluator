import {useEffect,useRef,useState} from 'react';
import {api,paint,wasFault,type Fault,type JournalItem,type Snapshot,type ThemeFrame} from '../bridge/client';

declare global { interface Window { __RESPECTH_THEME__?:ThemeFrame } }
export const initialTheme:ThemeFrame = window.__RESPECTH_THEME__ ?? {epoch:'1',theme:'light',material:'solid',reason:'initial',scale:1};

export function applyTheme(frame:ThemeFrame) {
  document.documentElement.dataset.theme = frame.theme;
  document.documentElement.dataset.material = frame.material;
}
applyTheme(initialTheme);

type Model = {snapshot:Snapshot|null; session:string; live:boolean; status:string; events:JournalItem[]; fault?:Fault};
type Frame = {workspace_id:string;epoch:string;item:JournalItem};

export function useWorkspace() {
  const [model,set] = useState<Model>({snapshot:null,session:'',live:false,status:'正在连接 L2',events:[]});
  const ctl = useRef<{connect:(resource?:string)=>Promise<void>; refresh:()=>Promise<void>}>({connect:async()=>{},refresh:async()=>{}});
  useEffect(()=>{
    let closed=false, link='', id='', epoch:string|null=null, seen='0', fence='0';
    let serial=0, retry=0, ready=false, reauthenticated=false, queued:Frame[]=[];
    let trusted='0';
    let timer:number|undefined, busy=false, due=false, linkLive=false;
    const links=new Map<string,string>();
    const unsubscribe: Array<()=>void>=[];
    const valid=(ticket:number)=>!closed && ticket===serial;
    const setFault=(fault:Fault)=>set(m=>({...m,fault,status:'等待同步',live:false}));

    function schedule() {
      due=true;
      if (!epoch || timer!==undefined || busy) return;
      timer=window.setTimeout(()=>{timer=undefined;void update();},45);
    }
    async function update() {
      if (!epoch || busy) {due=true;return;}
      const ticket=serial, streamEpoch=epoch;
      busy=true;due=false;
      try {
        const batch=queued.splice(0).filter(f=>f.epoch===streamEpoch && f.workspace_id===id);
        const log: JournalItem[]=[];
        let candidate=trusted;
        for (const {item} of batch) {
          if (BigInt(item.seq) <= BigInt(candidate)) continue;
          if (BigInt(item.seq) !== BigInt(candidate)+1n) throw {code:'SnapshotRequired',reason:'事件序列不连续'};
          candidate=item.seq;log.push(item);
        }
        seen=candidate;
        const snapshot = await api.snapshot(link);
        if (!valid(ticket)) return;
        if (snapshot.workspace_id!==id || BigInt(snapshot.last_event_seq)<BigInt(seen)) throw {code:'SnapshotRequired'};
        fence=snapshot.last_event_seq;
        set(m=>({...m,snapshot,
          events:[...new Map([...m.events,...log].map(event=>[event.seq,event])).values()].slice(-512),
          live:false,status:'同步到 '+seen,fault:undefined}));
        await paint();
        if (!valid(ticket)) return;
        await api.ack(link,streamEpoch,seen);
        if (!valid(ticket)) return;
        trusted=seen;
        const live=linkLive && BigInt(seen)>=BigInt(fence) && snapshot.state.permissions.write;
        if (live) retry=0;
        set(m=>({...m,live,status:live?'已连接 · 水位 '+seen:'同步到 '+seen}));
      } catch (e) {
        if (valid(ticket)) reconnect(wasFault(e));
      } finally { busy=false;if(due && valid(ticket)) schedule(); }
    }
    function reconnect(fault:Fault) {
      if (closed || !epoch) return;
      epoch=null;linkLive=false;setFault(fault);
      if(fault.status===403||fault.code==='Forbidden')return;
      if(fault.status===401||fault.code==='Unauthorized'){
        if(reauthenticated)return;
        reauthenticated=true;void connect();return;
      }
      if (retry<3) {
        const ticket=serial;
        window.setTimeout(()=>{if(valid(ticket)&&!epoch)void connect();},[250,500,1000][retry++]);
      }
    }
    async function connect(resource?:string) {
      const ticket=++serial;
      epoch=null;linkLive=false;queued=[];
      set(m=>({...m,live:false,status:'正在鉴权',fault:undefined}));
      try {
        const login=await api.connect(resource);
        if(!valid(ticket)) return;
        const changed = id!==login.workspace_id;
        link=login.session;id=login.workspace_id;
        trusted=login.trusted_ack??login.snapshot.last_event_seq;
        seen=trusted;fence=login.snapshot.last_event_seq;
        set(m=>({...m,session:link,snapshot:login.snapshot,events:changed?[]:m.events,status:'正在补流'}));
        const e=await api.watch(link,seen);
        if (!valid(ticket) || !e) return;
        epoch=e;linkLive=links.get(e)==='streaming';
        schedule();
      } catch(e) {if(valid(ticket))setFault(wasFault(e));}
    }
    async function start() {
      unsubscribe.push(await api.event(frame=>{if(closed)return;queued.push(frame);schedule();}));
      unsubscribe.push(await api.link(frame=>{
        links.set(frame.epoch,frame.state);
        if(frame.epoch!==epoch)return;
        if(frame.state==='streaming'){linkLive=true;schedule();}
        if(frame.state==='lost')reconnect(frame.fault??{code:'LinkLost'});
      }));
      unsubscribe.push(await api.reset(frame=>{if(frame.epoch===epoch)reconnect({code:'SnapshotRequired',reason:frame.reason});}));
      unsubscribe.push(await api.theme(frame=>{
        applyTheme({...frame,material:'solid'});
        void paint().then(async()=>{applyTheme(frame);await api.frame(frame.epoch);});
      }));
      if(closed) {unsubscribe.forEach(fn=>fn());return;}
      ready=true;
      await document.fonts.ready;
      await api.frame(initialTheme.epoch);
      await connect();
    }
    ctl.current={connect:async(resource)=>{if(ready){retry=0;reauthenticated=false;await connect(resource);}},refresh:async()=>{await update();}};
    void start().catch(e=>{setFault(wasFault(e));void api.frame(initialTheme.epoch);});
    return ()=>{closed=true;unsubscribe.forEach(fn=>fn());if(timer!==undefined)clearTimeout(timer);};
  },[]);
  return {...model, connect:(resource?:string)=>ctl.current.connect(resource), refresh:()=>ctl.current.refresh()};
}
