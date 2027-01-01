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
  function warmLocks(){
    const locks=root.navigator?.locks;
    if(!locks||typeof locks.request!=='function')return Promise.resolve();
    try{
      return Promise.resolve(locks.request(NAME+'-ready',()=>{})).catch(()=>{});
    }catch(_){
      return Promise.resolve();
    }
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
  function checkingExit(){
    return !retired&&active?.slot===GUEST&&active.checkingExit===true;
  }
  async function confirmGuest(){
    if(!checkingExit())return;
    await enqueue(async()=>{
      if(!checkingExit())return;
      active=await current('readwrite',(_,{meta,pointer})=>{
        const next={slot:pointer.slot,epoch:pointer.epoch};
        meta.put(next,ACTIVE);
        return next;
      });
      root.dispatchEvent(new CustomEvent('bookai-exit-check'));
      announce();
    });
  }
  function listen(){
    const check=async()=>{
      if(retired||switching||!active)return;
      try{
        const marker=await readControl(ACTIVE);
        if(switching||retired)return;
        if(!same(marker,active))retire(true,marker);
        else if(checkingExit()&&!marker.checkingExit){
          active=marker;
          root.dispatchEvent(new CustomEvent('bookai-exit-check'));
        }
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
  // Slot names are either guest or fixed-length hex digests, never reader keys.
  // A slash and its immediate successor bound the entire slot, even for Unicode.
  const rowKey=(slot,key)=>slot+'/'+key;
  const fullSlot={entries:null,records:null,pending:null,device:true,history:true};
  function readRows(store,slot,keys){
    if(keys!==null){
      const requests=(keys||[]).map(key=>[key,store.get(rowKey(slot,key))]);
      return ()=>new Map(requests.filter(([,q])=>q.result!==undefined).map(([key,q])=>[key,q.result]));
    }
    const prefix=rowKey(slot,'');
    const range=root.IDBKeyRange?.bound(prefix,slot+'0',false,true);
    const names=store.getAllKeys(range);
    const values=store.getAll(range);
    return ()=>{
      const rows=new Map();
      names.result.forEach((key,index)=>{
        if(typeof key==='string'&&key.startsWith(prefix))rows.set(key.slice(prefix.length),values.result[index]);
      });
      return rows;
    };
  }
  function writeRows(store,slot,prior,next){
    for(const [key,value] of next){
      if(prior.get(key)!==value)store.put(value,rowKey(slot,key));
    }
    for(const key of prior.keys()){
      if(!next.has(key))store.delete(rowKey(slot,key));
    }
  }
  // A normal edit asks only for its touched keys. Full ranges are for startup,
  // handoff and explicit list operations. Never await inside an IDB callback.
  async function transaction(slots,mode,work,expected=active,plan=fullSlot){
    const tx=connection.transaction(stores,mode);
    const done=complete(tx);
    const meta=tx.objectStore(META);
    const ids=[...new Set(slots)];
    const device=plan.device?meta.get(DEVICE):null;
    const history=plan.history?meta.get('legacy'):null;
    const exit=plan.history?meta.get('exit-intent'):null;
    const requests=ids.map(id=>({
      entries:readRows(tx.objectStore(STORE),id,plan.entries),
      records:readRows(tx.objectStore(RECORDS),id,plan.records),
      pending:readRows(tx.objectStore(OUTBOX),id,plan.pending),
      deleted:meta.get('deleted:'+id),
      aux:plan.history?meta.get('aux:'+id):null
    }));
    let output,problem;
    const pointer=meta.get(ACTIVE);
    pointer.onsuccess=()=>{
      try{
        if(expected&&!same(expected,pointer.result)){
          tx.abort();
          return;
        }
        const scopes=new Map();
        const originals=new Map();
        ids.forEach((id,i)=>{
          const q=requests[i];
          const scope={entries:q.entries(),records:q.records(),pending:q.pending(),
            deleted:!!q.deleted.result,aux:new Map(q.aux?.result)};
          scopes.set(id,scope);
          if(mode==='readwrite')originals.set(id,unpack(scope.entries,scope.records,scope.pending));
        });
        const updates=new Map();
        const save=(id,state)=>updates.set(id,state);
        output=work({meta,scopes,device:new Map(device?.result),pointer:pointer.result,
          legacy:history?.result,exit:exit?.result,save});
        for(const [id,state] of updates){
          const before=originals.get(id);
          if(!before)throw Error('missing_slot');
          writeRows(tx.objectStore(STORE),id,before.entries,state.entries);
          writeRows(tx.objectStore(RECORDS),id,before.records,state.records);
          writeRows(tx.objectStore(OUTBOX),id,before.pending,state.pending);
        }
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
  async function current(mode,action,plan={}){
    if(!active||retired)throw Error('inactive_slot');
    return transaction([active.slot],mode,ctx=>{
      const state=ctx.scopes.get(active.slot);
      if(state.deleted)throw Error('account_deleted');
      return action(state,ctx);
    },active,plan);
  }
  function update(key,value,map){
    if(value===null)map.delete(key);
    else map.set(key,value);
  }
  // Update only the affected cache cells. In particular a progress write never
  // materializes the snapshot, the notes array or a different pending record.
  function patchCache(state,keys){
    if(retired)return;
    for(const key of keys){
      const fresh=new Map();
      if(state.entries.has(key))fresh.set(key,state.entries.get(key));
      for(const w of writes){
        if(w.key===key)api.patch(fresh,key,w.before,w.after);
      }
      update(key,fresh.get(key)??null,cache);
    }
  }
  async function localWrite(write){
    if(retired)return;
    const {key,before,after}=write;
    if(deviceKeys.has(key)){
      await current('readwrite',(_,{device,meta})=>{
        update(key,after,device);
        meta.put([...device],DEVICE);
      },{device:true});
      writes=writes.filter(item=>item!==write);
      status(null);
      return;
    }
    const previous=new Map((await api.records(key,before)).map(row=>[row.record_id,row]));
    const next=new Map((await api.records(key,after)).map(row=>[row.record_id,row]));
    const edits=[];
    for(const [id,record] of next){
      const prior=previous.get(id);
      if(prior&&JSON.stringify(prior.payload)===JSON.stringify(record.payload))continue;
      edits.push(record);
    }
    for(const [id,record] of previous){
      if(!next.has(id))edits.push({...record,deleted:true});
    }
    const keys=[key];
    if(key==='storymemory.userMemories.v1'||key==='storymemory.annotations.v2')keys.push(snapshotKey);
    const result=await current('readwrite',(state,{save})=>{
      const currentView=(state.entries.get(key)??null)===before;
      const progress=key==='storymemory.readingProgress.v1';
      if(currentView){
        update(key,after,state.entries);
        if(api.shape(key))syncCopies(state.entries);
      }else if(!progress)api.patch(state.entries,key,before,after);
      for(let record of edits){
        const prior=state.records.get(record.record_id);
        record.updated_at=Math.max(Date.now(),record.updated_at,(prior?.updated_at||0)+1);
        if(progress){
          // An up-to-date edit normally contains the union already. A stale tab
          // must instead add its changes to the row committed by the other tab.
          const merged=api.reconcile(prior,record,currentView);
          if(!currentView||merged!==record)api.apply(merged,state.entries);
          if(merged===prior)continue;
          record=merged;
        }
        state.records.set(record.record_id,record);
        state.pending.set(record.record_id,record);
      }
      save(active.slot,state);
      return state;
    },{entries:keys,records:edits.map(record=>record.record_id)});
    writes=writes.filter(item=>item!==write);
    patchCache(result,keys);
    status(null);
    if(edits.length)root.dispatchEvent(new CustomEvent('bookai-storage-change',{detail:{key}}));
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
    const changed=new Set();
    let upload=false;
    for(const [id,row] of rows){
      const old=state.records.get(id);
      const record=api.reconcile(old,row,!pending);
      if(record===old)continue;
      const combined=record!==row;
      if(combined)upload=true;
      if(combined||pending?.has(id))state.pending.set(id,record);
      else state.pending.delete(id);
      if(old?.updated_at===record.updated_at&&old.deleted===record.deleted&&
          JSON.stringify(old.payload)===JSON.stringify(record.payload))continue;
      api.apply(record,state.entries);
      state.records.set(id,record);
      changed.add(record.payload._bookai.key);
    }
    return {keys:[...changed],upload};
  }
  function isSlotKey(key){
    return typeof key==='string'&&(key.startsWith('account:')||key.startsWith(rowKey(GUEST,'')));
  }
  // Validate independently. A damaged outbox row must not replace a valid
  // stored row with the same id, or hide the rest of the migration.
  function usableItem(item){
    if(!item||typeof item!=='object'||Array.isArray(item))return false;
    // A malformed key that cannot be converted to text would reject the whole
    // collection in the record builder. Validate each candidate first.
    try{
      for(const field of ['id','clientRecordId','book_id','bookId','current_work_key','contentId',
        'canonicalLocator','canonical_locator','locator','furthest_read_locator','context','unit',
        'contentKey','book','updatedAt','clientUpdatedAt','createdAt']){
        if(item[field]!=null)String(item[field]);
      }
      return true;
    }catch(_){return false;}
  }
  function validLegacy(row,id){
    if(!api.valid(row)||row.record_id!==id)return false;
    if(!api.isPurgedRecord(row)&&!usableItem(row.payload.value))return false;
    try{
      const serialized=JSON.stringify(row);
      return api.valid(JSON.parse(serialized));
    }catch(_){return false;}
  }
  function legacyRows(input,stats){
    const result=new Map();
    for(const [id,row] of input){
      if(isSlotKey(id))continue;
      if(validLegacy(row,id))result.set(id,row);
      else stats.skipped++;
    }
    return result;
  }
  function cleanLegacy(key,raw,stats){
    if(typeof raw!=='string'){
      stats.skipped++;
      return null;
    }
    const mode=api.shape(key);
    if(!mode&&key!==snapshotKey)return raw;
    let value;
    try{value=JSON.parse(raw);}
    catch(_){
      stats.skipped++;
      return null;
    }
    const object=item=>item!==null&&typeof item==='object'&&!Array.isArray(item);
    const keep=item=>{
      if(usableItem(item))return true;
      stats.skipped++;
      return false;
    };
    const count=stats.skipped;
    if(mode==='array'&&Array.isArray(value))value=value.filter(keep);
    else if(mode==='items'&&object(value)&&Array.isArray(value.items))value.items=value.items.filter(keep);
    else if(mode==='works'&&object(value)&&object(value.works)){
      for(const [id,item] of Object.entries(value.works)){
        if(!keep(item))delete value.works[id];
      }
    }else if(key===snapshotKey&&object(value)){
      for(const name of ['memories','annotations']){
        if(Array.isArray(value[name]))value[name]=value[name].filter(keep);
      }
    }else if(mode!=='value'||!usableItem(value)){
      stats.skipped++;
      return null;
    }
    return stats.skipped===count?raw:JSON.stringify(value);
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
      const stats={skipped:0};
      const knownOwner=!owner||typeof owner==='string';
      // Without a trustworthy owner, keep the original in place rather than
      // assigning private content to the next guest.
      const slot=knownOwner&&owner?await slotFor(owner):GUEST;
      const removed=[];
      for(const [key,v] of meta){
        if(v&&typeof key==='string'&&key.startsWith('deleted:')&&!key.startsWith('deleted:account:'))removed.push(await slotFor(key.slice('deleted:'.length)));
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
      if(!knownOwner){
        stats.skipped=records.size+pending.size+incoming.size+fromNative.size;
        return {slot,incoming:new Map(),fromNative:new Map(),rows:new Map(),queued:new Map(),removed,stats};
      }
      const rows=legacyRows(records,stats);
      const queued=legacyRows(pending,stats);
      for(const [id,row] of queued){
        const stored=rows.get(id);
        if(!stored||stored.updated_at<row.updated_at)rows.set(id,row);
        else if(stored.updated_at>row.updated_at)queued.delete(id);
      }
      return {slot,incoming,fromNative,rows,queued,removed,stats};
    }finally{db.close();}
  }
  async function prepare(source,history){
    const {slot,incoming,rows,queued,fromNative,stats}=source;
    if(!history?.nativeDone){
      for(const [key,value] of fromNative)incoming.set(key,value);
    }
    const stamps=new Map();
    for(const [key,original] of incoming){
      const raw=cleanLegacy(key,original,stats);
      if(raw===null){
        incoming.delete(key);
        fromNative.delete(key);
        continue;
      }
      incoming.set(key,raw);
      if(fromNative.has(key))fromNative.set(key,raw);
      if(!api.shape(key)){
        stamps.set(key,await digest(raw));
        continue;
      }
      for(const record of await api.records(key,raw)){
        const id=record.record_id;
        if(!api.valid(record)){
          stats.skipped++;
          fromNative.delete(key);
          continue;
        }
        if(!rows.has(id)){
          rows.set(id,record);
          queued.set(id,record);
        }
      }
    }
    if(stats.skipped)root.console?.warn('bookai_legacy_skipped',stats.skipped);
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
        pointer.checkingExit=true;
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
    // Use a differently named lock first so the initial lock requests cannot
    // be granted out of order. Never wait on NAME here: another tab may hold it.
    await warmLocks();
    const cleanup=await readControl('pending-cleanup');
    if(cleanup)await finishDeletion(cleanup);
    const history=await readControl('legacy');
    const source=await prepare(await legacySnapshot(),history);
    const home=source.slot===GUEST&&history?.guestHome?history.guestHome:source.slot;
    active=await transaction([home,...source.removed],'readwrite',ctx=>importInto(ctx,source),null);
    if(source.interruptedExit)announce();
    listen();
    const loaded=await current('readonly',(state,{device})=>({state,device}),{entries:null,device:true});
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
    const empty=!destination.records.size;
    for(const [key,raw] of guest.entries){
      // Record keys sort by hash, not reader order. Adopt the original ordering
      // when the destination is empty, then reconcile revisions and tombstones.
      if(empty||!keys.has(key))combine(destination.entries,key,raw);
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
    return current('readonly',state=>[...state.pending.values()],{pending:null});
  }
  function acknowledge(account,records){
    return enqueue(async()=>{
      const slot=await verify(account);
      await current('readwrite',(state,{save})=>{
        for(const record of records){
          if(state.pending.get(record.record_id)?.updated_at===record.updated_at)state.pending.delete(record.record_id);
        }
        save(slot,state);
      },{pending:records.map(row=>row.record_id)});
    });
  }
  function merge(account,records){
    return enqueue(async()=>{
      const slot=await verify(account);
      const keys=new Set();
      const ids=[];
      for(const record of records){
        if(!api.valid(record))throw Error('invalid_bookai_record');
        ids.push(record.record_id);
        keys.add(record.payload._bookai.key);
      }
      if(!ids.length)return;
      keys.add(snapshotKey);
      const result=await current('readwrite',(state,{save})=>{
        const rows=records.map(row=>[row.record_id,row]);
        const merged=mergeRows(state,rows);
        save(slot,state);
        return {state,...merged};
      },{entries:[...keys],records:ids,pending:ids});
      if(retired)return;
      patchCache(result.state,keys);
      if(result.keys.length){
        applyingRemote=true;
        try{root.dispatchEvent(new CustomEvent('bookai-storage-remote',{detail:{keys:result.keys}}));}
        finally{applyingRemote=false;}
      }
      return result.upload;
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
    return current('readonly',state=>[...state.records.values()],{records:null});
  }
  async function getRecord(id){
    await flush();
    return current('readonly',state=>state.records.get(id)||null,{records:[id]});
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
      },{entries:null,records:Array.isArray(ids)?ids:[],device:true});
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
      },{records:null,pending:null});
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
                if(!isSlotKey(key))store.delete(key);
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
      },fullSlot);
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
    return current('readonly',(state,{device})=>(deviceKeys.has(key)?device:state.entries).get(key)??null,
      deviceKeys.has(key)?{device:true}:{entries:[key]});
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
    selectAccount,markExit,checkingExit,confirmGuest,releaseAccount:()=>switchTo(null,{logout:true}),
    consumeGuestReload(){
      try{
        const key='bookai.guestReload.v1';
        const saved=root.sessionStorage.getItem(key);
        root.sessionStorage.removeItem(key);
        return active?.slot===GUEST&&!checkingExit()&&saved===String(active.epoch);
      }catch(_){return false;}
    },
    block:()=>retire(false),isCurrent,clearDeletedAccount,listRecords,getRecord,purgeTrashRecords,purgeExpiredTombstones});
})(window);
