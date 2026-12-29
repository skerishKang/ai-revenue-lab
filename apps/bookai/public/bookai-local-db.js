/* Each document is pinned to one durable slot and generation. The reader's
   synchronous adapter never follows the pointer into another person's data. */
(function(root){
  'use strict';
  const LEGACY='bookai-local-v1';
  const NAME='bookai-slots-v1';
  const GUEST='guest';
  const STORE='entries', META='meta', RECORDS='records', OUTBOX='outbox';
  const stores=[STORE,RECORDS,OUTBOX,META];
  const ACTIVE='active', DEVICE='device', MARKER='legacy-localstorage-migrated-v1';
  const SETTINGS='storymemory.readerSettings.v1';
  const VIEW='storymemory.viewDefault.v1', ANSWER='storymemory.answerDefault.v1';
  const snapshotKey='storymemory.store.v1';
  const allowed=key=>key.startsWith('storymemory.') &&
    !/^storymemory\.(authBridgeState|installationId)\./.test(key);
  const deviceKeys=new Set([SETTINGS,VIEW,ANSWER,'storymemory.motionFactor','storymemory.libraryOrder.v1',
    'storymemory.lastHighlightClass','storymemory.authGate.dismissed.v1']);
  const api=root.BookAIRecords;
  let connection, native, cache, active, channel;
  let tail=Promise.resolve(), failure=null, writes=[], applyingRemote=false, retired=false, switching=false;
  function open(name){
    return new Promise((resolve,reject)=>{
      const request=indexedDB.open(name,2);
      request.onupgradeneeded=()=>{
        for(const store of stores){
          if(!request.result.objectStoreNames.contains(store))request.result.createObjectStore(store);
        }
      };
      request.onsuccess=()=>{
        request.result.onversionchange=()=>request.result.close();
        resolve(request.result);
      };
      request.onerror=()=>reject(request.error);
      request.onblocked=()=>reject(new Error('indexeddb_blocked'));
    });
  }
  function complete(tx){
    return new Promise((resolve,reject)=>{
      tx.oncomplete=resolve;
      tx.onabort=tx.onerror=()=>reject(tx.error||new Error('indexeddb_failed'));
    });
  }
  async function digest(value){
    const sum=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(value));
    return Array.from(new Uint8Array(sum),v=>v.toString(16).padStart(2,'0')).join('');
  }
  async function slotFor(account){
    if(typeof account!=='string'||!account)throw Error('invalid_account');
    return 'account:'+await digest(account);
  }
  function parse(raw){
    try{return JSON.parse(raw)||{};}catch(_){return {};}
  }
  function status(error){
    root.dispatchEvent(new CustomEvent('bookai-storage-status',{detail:{
      error:error?String(error.message||error):null,pending:writes.length>0
    }}));
  }
  function enqueue(task,durable=false,mode=null){
    const previous=tail;
    // Reserve a place before asynchronous record preparation. A handoff waits
    // for accepted edits in all tabs, not just those with an open transaction.
    const run=()=>previous.then(task);
    const locks=root.navigator?.locks;
    const result=mode&&locks?locks.request(NAME,{mode},run):run();
    tail=result.catch(error=>{
      if(durable){
        failure=error;
        status(error);
      }
    });
    return result;
  }
  async function flush(){
    await tail;
    if(failure)throw failure;
  }
  function same(a,b){return a?.slot===b?.slot&&a?.epoch===b?.epoch;}
  function hide(reload){
    if(root.document?.body){
      // Retire the whole document before navigation. Removing every control
      // during unload breaks handlers still completing in the outgoing page.
      root.document.documentElement.style.display='none';
      root.document.body.inert=true;
      root.document.body.hidden=true;
      if(!reload)root.document.body.replaceChildren();
    }
    root.dispatchEvent(new CustomEvent('bookai-slot-retired'));
  }
  function retire(reload,next){
    if(retired)return;
    if(reload&&next?.slot===GUEST){
      try{root.sessionStorage.setItem('bookai.guestReload.v1',String(next.epoch));}catch(_){}
    }
    retired=true;
    cache?.clear();
    writes=[];
    hide(reload);
    if(reload)root.location?.reload();
  }
  function announce(){
    channel?.postMessage('changed');
    try{native.setItem('bookai.slotNotice.v1',String(active.epoch)+':'+Date.now());}catch(_){}
  }
  function listen(){
    const check=async()=>{
      if(retired||switching||!active)return;
      try{
        const marker=await readControl(ACTIVE);
        if(!switching&&!same(marker,active))retire(true,marker);
      }catch(_){retire(false);}
    };
    if(root.BroadcastChannel){
      try{
        channel=new root.BroadcastChannel(NAME);
        channel.onmessage=check;
      }catch(_){channel=null;}
    }
    root.addEventListener?.('storage',event=>{
      if(event.key==='bookai.slotNotice.v1')check();
    });
    root.addEventListener?.('pageshow',check);
    root.document?.addEventListener?.('visibilitychange',check);
  }
  async function readControl(key){
    const tx=connection.transaction(META,'readonly');
    const done=complete(tx);
    const request=tx.objectStore(META).get(key);
    await done;
    return request.result;
  }
  function unpack(entries,records,pending){
    return {entries:new Map(entries),records:new Map(records),pending:new Map(pending)};
  }
  // The slot key selects the three maps. Never scan other people's records.
  // All reads, the pointer check and writes share one IndexedDB transaction.
  async function transaction(slots,mode,work,expected=active){
    const tx=connection.transaction(stores,mode);
    const done=complete(tx);
    const meta=tx.objectStore(META);
    const ids=[...new Set(slots)];
    const read=(name,key)=>tx.objectStore(name).get(key);
    const pointer=meta.get(ACTIVE);
    const device=meta.get(DEVICE);
    const exit=meta.get('exit-intent');
    const parts=ids.map(id=>[read(STORE,id),read(RECORDS,id),read(OUTBOX,id),meta.get('deleted:'+id),meta.get('aux:'+id)]);
    let output,problem;
    // The last request runs synchronously inside the transaction; never await a
    // hash, a session response or UI work between the decision and the write.
    const finish=meta.get('legacy');
    finish.onsuccess=()=>{
      try{
        if(expected&&!same(expected,pointer.result)){
          tx.abort();
          return;
        }
        const scopes=new Map();
        ids.forEach((id,i)=>{
          const [entries,records,pending,deleted,aux]=parts[i];
          const scope=unpack(entries.result,records.result,pending.result);
          scope.deleted=!!deleted.result;
          scope.aux=new Map(aux.result);
          scopes.set(id,scope);
        });
        const deviceMap=new Map(device.result);
        const save=(id,state)=>{
          for(const [name,map] of [[STORE,state.entries],[RECORDS,state.records],[OUTBOX,state.pending]]){
            const store=tx.objectStore(name);
            if(map.size)store.put([...map],id);
            else store.delete(id);
          }
        };
        output=work({meta,scopes,device:deviceMap,pointer:pointer.result,legacy:finish.result,exit:exit.result,save});
      }catch(error){
        problem=error;
        tx.abort();
      }
    };
    try{await done;}catch(error){throw problem||error;}
    return output;
  }
  function restoreCache(state,device){
    if(retired)return;
    cache=new Map([...state.entries,...device]);
    for(const w of writes)api.patch(cache,w.key,w.before,w.after);
  }
  async function current(mode,action){
    if(!active||retired)throw Error('inactive_slot');
    return transaction([active.slot],mode,ctx=>{
      const state=ctx.scopes.get(active.slot);
      if(state.deleted)throw Error('account_deleted');
      return action(state,ctx);
    });
  }
  function update(key,value,map){
    if(value===null)map.delete(key);
    else map.set(key,value);
  }
  async function localWrite(write){
    if(retired)return;
    const {key,before,after}=write;
    const previous=new Map((await api.records(key,before)).map(row=>[row.record_id,row]));
    const next=new Map((await api.records(key,after)).map(row=>[row.record_id,row]));
    let changed=false;
    const result=await current('readwrite',(state,{device,meta,save})=>{
      if(deviceKeys.has(key)){
        update(key,preference(key,after),device);
        meta.put([...device],DEVICE);
      }else{
        const stage=record=>{
          const prior=state.records.get(record.record_id);
          record.updated_at=Math.max(Date.now(),record.updated_at,(prior?.updated_at||0)+1);
          state.records.set(record.record_id,record);
          state.pending.set(record.record_id,record);
          changed=true;
        };
        for(const [id,record] of next){
          const prior=previous.get(id);
          if(prior&&JSON.stringify(prior.payload)===JSON.stringify(record.payload))continue;
          stage(record);
        }
        for(const [id,record] of previous){
          if(!next.has(id))stage({...record,deleted:true});
        }
        if((state.entries.get(key)??null)===before){
          update(key,after,state.entries);
          if(api.shape(key))syncCopies(state.entries);
        }else api.patch(state.entries,key,before,after);
        save(active.slot,state);
      }
      return {state,device};
    });
    writes=writes.filter(item=>item!==write);
    restoreCache(result.state,result.device);
    status(null);
    if(changed)root.dispatchEvent(new CustomEvent('bookai-storage-change'));
  }
  function edit(key,value){
    if(applyingRemote||retired)return;
    if(switching)throw Error('slot_changing');
    if(!allowed(key))return value===null?native.removeItem(key):native.setItem(key,value);
    if(failure)throw failure;
    const before=cache.get(key)??null;
    const after=deviceKeys.has(key)?preference(key,value):value;
    if(before===after)return;
    update(key,after,cache);
    const write={key,before,after};
    writes.push(write);
    enqueue(()=>localWrite(write),true,'shared').catch(()=>{});
  }
  function keys(){
    const other=Array.from({length:native.length},(_,i)=>native.key(i)).filter(k=>k&&!allowed(k));
    return [...cache.keys(),...other];
  }
  const storage={
    get length(){return keys().length;},
    key:index=>keys()[index]??null,
    getItem(key){return allowed(String(key))?(cache.get(String(key))??null):native.getItem(key);},
    setItem(key,value){edit(String(key),String(value));},
    removeItem(key){edit(String(key),null);},
    clear(){for(const key of [...cache.keys()])this.removeItem(key);}
  };
  const choices={
    font:['noto-sans-kr','pretendard-system','serif'],fontSize:['sm','base','lg','xl'],
    lineHeight:['tight','relaxed','loose'],theme:['default','light','sepia','dark','glass'],
    englishMode:['show','compact','hide'],verseNumbers:[true,false]
  };
  function preference(key,raw){
    if(raw===null)return null;
    if(key===SETTINGS){
      const values=parse(raw);
      const safe={version:1};
      for(const [k,options] of Object.entries(choices)){
        if(options.includes(values[k]))safe[k]=values[k];
      }
      return JSON.stringify(safe);
    }
    if(key===ANSWER)return ['browse','first_read'].includes(raw)?raw:null;
    if(key===VIEW)return ['page','flow'].includes(raw)?raw:null;
    if(key==='storymemory.motionFactor')return Number.isFinite(Number(raw))?String(Number(raw)):null;
    if(key==='storymemory.libraryOrder.v1')return ['shelf','recent'].includes(raw)?raw:null;
    if(key==='storymemory.lastHighlightClass')return /^hl-(yellow|mint|pink|blue)$/.test(raw)?raw:null;
    return raw==='1'?raw:null;
  }
  function syncCopies(entries){
    if(!entries.has(snapshotKey))return;
    const value=parse(entries.get(snapshotKey));
    for(const [name,key] of [['memories','userMemories.v1'],['annotations','annotations.v2'],
      ['recall','recallState.v1'],['entityLedger','contextEntityLedger.v1']]){
      const raw=entries.get('storymemory.'+key);
      if(raw)value[name]=parse(raw);
    }
    entries.set(snapshotKey,JSON.stringify(value));
  }
  function combine(entries,key,raw){
    const old=entries.get(key);
    if(!old||old===raw){
      entries.set(key,raw);
      return;
    }
    const a=parse(old),b=parse(raw);
    if(Array.isArray(a)&&Array.isArray(b)){
      const seen=new Set(a.map(v=>v?.id||JSON.stringify(v)));
      entries.set(key,JSON.stringify(a.concat(b.filter(v=>!seen.has(v?.id||JSON.stringify(v))))));
    }else if(key==='storymemory.recallState.v1'||key==='storymemory.contextEntityLedger.v1'){
      for(const [item,data] of Object.entries(b)){
        if(!Object.hasOwn(a,item)||(data?.lastReviewed||data?.updatedAt||0)>(a[item]?.lastReviewed||a[item]?.updatedAt||0)){
          Object.defineProperty(a,item,{value:data,enumerable:true,configurable:true});
        }
      }
      entries.set(key,JSON.stringify(a));
    }else if(b.updatedAt>a.updatedAt)entries.set(key,raw);
  }
  function mergeRows(state,rows,pending){
    for(const [id,record] of rows){
      const old=state.records.get(id);
      if(old&&old.updated_at>=record.updated_at)continue;
      api.apply(record,state.entries);
      state.records.set(id,record);
      if(pending.has(id))state.pending.set(id,record);
      else state.pending.delete(id);
    }
  }
  async function legacySnapshot(){
    const db=await open(LEGACY);
    try{
      const tx=db.transaction(stores,'readonly');
      const done=complete(tx);
      const requests=stores.map(key=>{
        const store=tx.objectStore(key);
        return [store.getAllKeys(),store.getAll()];
      });
      await done;
      const [entries,records,pending,meta]=requests.map(([keys,values])=>new Map(keys.result.map((k,i)=>[k,values.result[i]])));
      const owner=meta.get('sync-owner');
      const slot=owner?await slotFor(owner):GUEST;
      const removed=[];
      for(const [key,v] of meta){
        if(v&&key.startsWith('deleted:')&&!key.startsWith('deleted:account:'))removed.push(await slotFor(key.slice('deleted:'.length)));
      }
      const incoming=new Map([...entries].filter(([key])=>typeof key==='string'&&allowed(key)));
      const fromNative=new Map();
      if(!meta.get(MARKER)){
        for(let i=0;i<native.length;i++){
          const key=native.key(i);
          if(!key||!allowed(key))continue;
          const raw=native.getItem(key);
          if(raw!==null&&!incoming.has(key))fromNative.set(key,raw);
        }
      }
      const rows=new Map([...records].filter(([,row])=>!Array.isArray(row)));
      const queued=new Map([...pending].filter(([,row])=>!Array.isArray(row)));
      for(const [id,row] of queued){
        if(!rows.has(id)||rows.get(id).updated_at<row.updated_at)rows.set(id,row);
      }
      for(const [id,row] of rows){
        if(!api.valid(row)||row.record_id!==id)throw Error('invalid_legacy_record');
      }
      return {slot,incoming,fromNative,rows,queued,removed};
    }finally{db.close();}
  }
  async function prepare(source,history){
    const {slot,incoming,rows,queued,fromNative}=source;
    if(!history?.nativeDone){
      for(const [key,value] of fromNative)incoming.set(key,value);
    }
    const stamps=new Map();
    for(const [key,raw] of incoming){
      if(!api.shape(key)){
        stamps.set(key,await digest(raw));
        continue;
      }
      for(const record of await api.records(key,raw)){
        const id=record.record_id;
        if(!rows.has(id)){
          rows.set(id,record);
          queued.set(id,record);
        }
      }
    }
    return {...source,slot,stamps};
  }
  function importInto(ctx,source){
    const {meta,legacy={},device,save,scopes}=ctx;
    const {slot,rows,queued,incoming,removed,stamps}=source;
    const home=slot===GUEST&&legacy.guestHome?legacy.guestHome:slot;
    const state=scopes.get(home);
    if(!state)throw Error('migration_changed');
    const pointer={...(ctx.pointer||{slot:home,epoch:0})};
    if(ctx.exit){
      // A logout response can be lost when the tab closes. Do not reveal the
      // former slot or delete it until that same account is confirmed again.
      if(same(ctx.exit,pointer)&&pointer.slot!==GUEST){
        pointer.slot=GUEST;
        pointer.epoch++;
      }
      meta.delete('exit-intent');
      source.interruptedExit=true;
    }
    for(const id of removed){
      meta.put(true,'deleted:'+id);
      save(id,unpack());
      meta.delete('aux:'+id);
      meta.delete('since:'+id);
      if(pointer.slot===id){
        pointer.slot=GUEST;
        pointer.epoch++;
      }
    }
    if(!state.deleted&&!removed.includes(home)){
      if(!legacy.nativeDone){
        for(const [key,value] of source.fromNative){
          if(state.entries.has(key)&&state.entries.get(key)!==value)throw Error('migration_conflict');
        }
      }
      const versions=new Map(legacy.versions);
      const seen=new Map(legacy.stamps);
      let changed=false;
      const delta=new Map();
      for(const [id,row] of rows){
        const stamp=slot+'/'+id;
        if(versions.has(stamp)&&versions.get(stamp)>=row.updated_at)continue;
        versions.set(stamp,row.updated_at);
        delta.set(id,row.updated_at?row:{...row,updated_at:Date.now()});
      }
      for(const [key,hash] of stamps){
        const stamp=slot+'/'+key;
        const raw=incoming.get(key);
        if(seen.get(stamp)===hash)continue;
        if(deviceKeys.has(key)){
          const value=preference(key,raw);
          if(value!==null&&!device.has(key))device.set(key,value);
        }else if(!seen.has(stamp)||key!==snapshotKey){
          combine(state.entries,key,raw);
        }
        seen.set(stamp,hash);
        changed=true;
      }
      if(!device.has(VIEW)){
        const session=parse(incoming.get(snapshotKey)).activeSession;
        const view=preference(VIEW,session?.readerViewMode);
        if(view)device.set(VIEW,view);
      }
      if(!device.has(ANSWER)){
        const works=Object.values(parse(incoming.get('storymemory.readingProgress.v1')).works||{});
        const recent=works.filter(w=>preference(ANSWER,w?.reading_mode)).sort((a,b)=>b.updatedAt-a.updatedAt)[0];
        if(recent)device.set(ANSWER,recent.reading_mode);
      }
      const rawKeys=new Set([...delta.values()].map(row=>row.payload._bookai.key));
      if(!legacy.nativeDone){
        for(const [key,value] of source.fromNative){
          if(!deviceKeys.has(key)&&api.shape(key)&&!rawKeys.has(key)&&!state.entries.has(key))state.entries.set(key,value);
        }
      }
      if((!legacy.nativeDone&&source.fromNative.size)||delta.size||changed){
        mergeRows(state,delta,queued);
        syncCopies(state.entries);
        save(home,state);
        meta.put([...device],DEVICE);
        meta.put({...legacy,nativeHome:legacy.nativeHome||(source.fromNative.size?home:null),nativeDone:legacy.nativeDone||!!source.fromNative.size,
          versions:[...versions],stamps:[...seen]},'legacy');
      }
    }
    if(!ctx.pointer||pointer.epoch!==ctx.pointer.epoch||removed.length)meta.put(pointer,ACTIVE);
    return pointer;
  }
  async function init(storageSource=root.localStorage){
    native=storageSource;
    connection=await open(NAME);
    const cleanup=await readControl('pending-cleanup');
    if(cleanup)await finishDeletion(cleanup);
    const history=await readControl('legacy');
    const source=await prepare(await legacySnapshot(),history);
    const home=source.slot===GUEST&&history?.guestHome?history.guestHome:source.slot;
    active=await transaction([home],'readwrite',ctx=>importInto(ctx,source),null);
    if(source.interruptedExit)announce();
    listen();
    const loaded=await current('readonly',(state,{device})=>({state,device}));
    restoreCache(loaded.state,loaded.device);
    root.BookAIStorage=Object.freeze(storage);
    return {migrated:true,preserved:source.incoming.size};
  }
  async function verify(account){
    const slot=await slotFor(account);
    if(retired)throw Error('account_deleted');
    if(slot!==active.slot)throw Error('account_mismatch');
    return slot;
  }
  function migrateGuest(guest,destination){
    const keys=new Set([...guest.records.values()].map(row=>row.payload._bookai.key));
    for(const [key,raw] of guest.entries){
      if(!keys.has(key))combine(destination.entries,key,raw);
    }
    mergeRows(destination,guest.records,guest.pending);
    syncCopies(destination.entries);
  }
  function move(ctx,to,logout){
    const {scopes,meta,legacy={},save,device}=ctx;
    const from=ctx.pointer.slot;
    const previous=scopes.get(from);
    const target=scopes.get(to);
    if(target.deleted)throw Error('account_deleted');
    const pointer={slot:to,epoch:ctx.pointer.epoch+1};
    const pending=previous.pending.size;
    meta.delete('exit-intent');
    const changedView=from!==GUEST||target.entries.size||target.records.size||target.aux.size;
    if(target.aux.size){
      for(const [key,value] of target.aux)combine(target.entries,key,value);
      meta.delete('aux:'+to);
      save(to,target);
    }
    if(from===GUEST){
      migrateGuest(previous,target);
      save(to,target);
      save(from,unpack());
      if(!legacy.guestHome&&(legacy.nativeDone||legacy.versions?.some(([id])=>id.startsWith(GUEST+'/'))||legacy.stamps?.some(([id])=>id.startsWith(GUEST+'/')))){
        meta.put({...legacy,guestHome:to},'legacy');
      }
    }else if(logout&&!pending){
      // Review schedules and other local-only data have no record transport.
      // Keep only these private extras, never the unified reader snapshot.
      const extras=new Map([...previous.entries].filter(([key])=>!api.shape(key)&&key!==snapshotKey));
      if(extras.size)meta.put([...extras],'aux:'+from);
      save(from,unpack());
      meta.delete('since:'+from);
    }
    meta.put(pointer,ACTIVE);
    return {pointer,target,device,pending,changedView};
  }
  function switchTo(account,{logout=false,manual=false}={}){
    if(switching||retired)return Promise.reject(Error('inactive_slot'));
    switching=true;
    return enqueue(async()=>{
      try{
        if(failure)throw failure;
        const to=logout?GUEST:await slotFor(account);
        if(!logout&&await readControl('deleted:'+to))throw Error('account_deleted');
        if(to===active.slot){
          await current('readonly',()=>true);
          return {released:false,pending:0};
        }
        if(manual&&active.slot!==GUEST)throw Error('account_mismatch');
        const result=await transaction([active.slot,to],'readwrite',ctx=>move(ctx,to,logout));
        active=result.pointer;
        announce();
        // An empty destination adopting the exact guest snapshot has no former
        // reader state to restore. Every other switch retires the document.
        if(result.changedView&&!manual)retire(true,active);
        else restoreCache(result.target,result.device);
        return {released:logout,pending:result.pending,reloading:retired};
      }finally{switching=false;}
    },false,'exclusive');
  }
  function markExit(start){
    return enqueue(async()=>{
      if(failure)throw failure;
      await current('readwrite',(_,{meta})=>{
        if(start)meta.put(active,'exit-intent');
        else meta.delete('exit-intent');
      });
    });
  }
  async function selectAccount(account){
    if(await isCurrent(account))return {reloading:false};
    return switchTo(account);
  }
  async function bindAccount(account){
    if(active.slot===GUEST)return switchTo(account,{manual:true});
    if(await readControl('deleted:'+await slotFor(account)))throw Error('account_deleted');
    await verify(account);
    await current('readonly',()=>true);
  }
  async function pending(account){
    await flush();
    await verify(account);
    return current('readonly',state=>[...state.pending.values()]);
  }
  function acknowledge(account,records){
    return enqueue(async()=>{
      const slot=await verify(account);
      await current('readwrite',(state,{save})=>{
        for(const record of records){
          if(state.pending.get(record.record_id)?.updated_at===record.updated_at)state.pending.delete(record.record_id);
        }
        save(slot,state);
      });
    });
  }
  function merge(account,records){
    return enqueue(async()=>{
      const slot=await verify(account);
      const result=await current('readwrite',(state,{device,save})=>{
        const changed=new Map();
        for(const record of records){
          if(!api.valid(record))throw Error('invalid_bookai_record');
          const prior=changed.get(record.record_id)||state.records.get(record.record_id);
          if(!prior||record.updated_at>prior.updated_at)changed.set(record.record_id,record);
        }
        if(changed.size){
          mergeRows(state,changed,new Map());
          save(slot,state);
        }
        return {state,device,keys:[...new Set([...changed.values()].map(row=>row.payload._bookai.key))]};
      });
      if(retired)return;
      restoreCache(result.state,result.device);
      if(result.keys.length){
        applyingRemote=true;
        try{root.dispatchEvent(new CustomEvent('bookai-storage-remote',{detail:{keys:result.keys}}));}
        finally{applyingRemote=false;}
      }
    });
  }
  async function cursor(account){
    await flush();
    const slot=await verify(account);
    return await readControl('since:'+slot)||0;
  }
  function setCursor(account,value){
    return enqueue(async()=>{
      const slot=await verify(account);
      if(!Number.isSafeInteger(value)||value<0)throw Error('invalid_cursor');
      await current('readwrite',(_,{meta})=>meta.put(value,'since:'+slot));
    });
  }
  async function listRecords(){
    await flush();
    return current('readonly',state=>[...state.records.values()]);
  }
  async function getRecord(id){
    await flush();
    return current('readonly',state=>state.records.get(id)||null);
  }
  function purgeTrashRecords(ids,now=Date.now()){
    return enqueue(async()=>{
      const {state,device,removed}=await current('readwrite',(state,{save,device})=>{
        const removed=[];
        for(const id of new Set(Array.isArray(ids)?ids:[])){
          const old=state.records.get(id);
          if(!old?.deleted||api.isPurgedRecord(old))continue;
          const {key,mode,slot}=old.payload._bookai;
          const marker={...old,payload:{_bookai:{key,mode,slot},purged:true},
            updated_at:Math.max(Number(now)||Date.now(),old.updated_at+1)};
          if(!api.valid(marker))continue;
          api.apply(marker,state.entries);
          state.records.set(id,marker);
          state.pending.set(id,marker);
          removed.push(id);
        }
        if(removed.length)save(active.slot,state);
        return {state,device,removed};
      });
      restoreCache(state,device);
      if(removed.length){
        root.dispatchEvent(new CustomEvent('bookai-storage-change'));
        root.dispatchEvent(new CustomEvent('bookai-trash-change'));
      }
      return {purged:removed.length,ids:removed};
    });
  }
  function purgeExpiredTombstones(now=Date.now(),retentionDays=30){
    return enqueue(async()=>{
      const cutoff=now-Math.max(0,Number(retentionDays)||30)*86400000;
      const purged=await current('readwrite',(state,{save})=>{
        let count=0;
        for(const [id,record] of state.records){
          if(record.deleted&&record.updated_at<cutoff&&!state.pending.has(id)){
            state.records.delete(id);
            count++;
          }
        }
        if(count)save(active.slot,state);
        return count;
      });
      if(purged)root.dispatchEvent(new CustomEvent('bookai-trash-change'));
      return {purged};
    });
  }
  // Deletion is the only path that removes the previous reader's data. The
  // durable intent is retried on startup if the two databases were interrupted.
  async function finishDeletion(intent){
    const db=await open(LEGACY);
    try{
      const check=db.transaction(META,'readonly');
      const inspected=complete(check);
      const owner=check.objectStore(META).get('sync-owner');
      await inspected;
      const matches=owner.result?await slotFor(owner.result)===intent.slot:intent.ownsGuest;
      const tx=db.transaction(stores,'readwrite');
      const done=complete(tx);
      const meta=tx.objectStore(META);
      const actual=meta.get('sync-owner');
      actual.onsuccess=()=>{
        if(actual.result!==owner.result){
          tx.abort();
          return;
        }
        if(matches){
          for(const name of [STORE,RECORDS,OUTBOX]){
            const store=tx.objectStore(name);
            const keys=store.getAllKeys();
            keys.onsuccess=()=>{
              for(const key of keys.result){
                if(key!==GUEST&&!key.startsWith('account:'))store.delete(key);
              }
            };
          }
          meta.delete('sync-owner');
          if(owner.result)meta.delete('since:'+owner.result);
          meta.put({count:0},MARKER);
        }
        const deletedOwner=intent.account||(matches&&owner.result);
        if(deletedOwner)meta.put(true,'deleted:'+deletedOwner);
      };
      await done;
      if(matches||intent.ownsNative){
        for(const key of Array.from({length:native.length},(_,i)=>native.key(i))){
          if(key&&allowed(key)&&!deviceKeys.has(key))native.removeItem(key);
        }
      }
      const clean=connection.transaction(META,'readwrite');
      const committed=complete(clean);
      clean.objectStore(META).delete('pending-cleanup');
      await committed;
    }finally{db.close();}
  }
  async function clearDeletedAccount(account){
    if(!account||!active||active.slot!==await slotFor(account))return false;
    return enqueue(async()=>{
      const prior=await readControl('pending-cleanup');
      if(prior&&prior.slot===active.slot){
        await finishDeletion({...prior,account});
        return true;
      }
      const intent=await current('readwrite',(_,{meta,save,legacy={}})=>{
        const slot=active.slot;
        const ownsGuest=legacy.guestHome===slot;
        const task={slot,ownsGuest,ownsNative:legacy.nativeHome===slot||ownsGuest};
        save(slot,unpack());
        meta.delete('since:'+slot);
        meta.delete('aux:'+slot);
        meta.put(true,'deleted:'+slot);
        meta.put(task,'pending-cleanup');
        meta.put({slot:GUEST,epoch:active.epoch+1},ACTIVE);
        const keep=([stamp])=>!stamp.startsWith(slot+'/')&&!(ownsGuest&&stamp.startsWith(GUEST+'/'));
        meta.put({...legacy,guestHome:ownsGuest?null:legacy.guestHome,
          versions:(legacy.versions||[]).filter(keep),stamps:(legacy.stamps||[]).filter(keep)},'legacy');
        return task;
      });
      retired=true;
      cache.clear();
      writes=[];
      announce();
      await finishDeletion({...intent,account});
      return true;
    });
  }
  async function get(key){
    if(!allowed(key))return null;
    if(!connection)await init();
    await flush();
    return current('readonly',(state,{device})=>(deviceKeys.has(key)?device:state.entries).get(key)??null);
  }
  async function set(key,value){
    if(!allowed(key)||typeof value!=='string')throw Error('invalid_entry');
    if(!connection)await init({length:0});
    storage.setItem(key,value);
    await flush();
  }
  async function migrate(source){
    if(!connection)return init(source);
    const staged=[];
    for(let i=0;i<source.length;i++){
      const key=source.key(i);
      if(!key||!allowed(key))continue;
      const raw=source.getItem(key);
      if(cache.has(key)&&cache.get(key)!==raw){
        if((await readControl('legacy'))?.nativeDone)return {migrated:false};
        throw Error('migration_conflict');
      }
      staged.push([key,raw]);
    }
    if(!staged.length)return {migrated:false};
    return init(source);
  }
  async function isCurrent(account){
    if(!active||retired||switching||active.slot!==await slotFor(account))return false;
    return same(active,await readControl(ACTIVE))&&!switching&&!retired;
  }
  root.BookAILocalDB=Object.freeze({migrate,get,set,init,flush,bindAccount,pending,acknowledge,merge,cursor,setCursor,
    selectAccount,markExit,releaseAccount:()=>switchTo(null,{logout:true}),
    consumeGuestReload(){
      try{
        const key='bookai.guestReload.v1';
        const saved=root.sessionStorage.getItem(key);
        root.sessionStorage.removeItem(key);
        return active?.slot===GUEST&&saved===String(active.epoch);
      }catch(_){return false;}
    },
    block:()=>retire(false),isCurrent,clearDeletedAccount,listRecords,getRecord,purgeTrashRecords,purgeExpiredTombstones});
})(window);
