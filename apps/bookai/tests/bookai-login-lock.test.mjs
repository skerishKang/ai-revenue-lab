import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {webcrypto} from 'node:crypto';

const dbSource=fs.readFileSync(new URL('../public/bookai-local-db.js',import.meta.url),'utf8');
const recordsSource=fs.readFileSync(new URL('../public/bookai-records.js',import.meta.url),'utf8');
const LOCK='bookai-slots-v1';

function indexedDBFixture(){
  const stores=new Map();
  const connection={objectStoreNames:{contains:name=>stores.has(name)},close(){},
    createObjectStore:name=>stores.set(name,new Map()),
    transaction(names,mode){
      names=Array.isArray(names)?names:[names];let pending=0,finished=false,scheduled=false;
      const working=new Map(names.map(name=>[name,new Map(stores.get(name))]));
      const tx={error:null,abort(){if(finished)return;finished=true;tx.error=Error('transaction_aborted');queueMicrotask(()=>tx.onabort?.());},
        objectStore(name){
          const data=working.get(name);if(!data)throw Error('unknown_store');
          const read=value=>{const request={};pending++;queueMicrotask(()=>{
            if(!finished){request.result=value();request.onsuccess?.();}pending--;schedule();
          });return request;};
          return {get:key=>read(()=>data.get(key)),getAllKeys:()=>read(()=>[...data.keys()]),
            getAll:()=>read(()=>[...data.values()]),put:(value,key)=>data.set(key,structuredClone(value)),
            delete:key=>data.delete(key),clear:()=>data.clear()};
        }};
      function schedule(){if(scheduled)return;scheduled=true;setImmediate(()=>{
        scheduled=false;if(finished||pending)return;finished=true;
        if(mode==='readwrite')for(const [name,data] of working)stores.set(name,data);
        tx.oncomplete?.();
      });}
      schedule();return tx;
    }};
  return {stores,open(){const request={};queueMicrotask(()=>{
    request.result=connection;if(!stores.size)request.onupgradeneeded?.();request.onsuccess?.();
  });return request;}};
}

function storageFixture(){
  const rows=new Map([['storymemory.userMemories.v1',JSON.stringify([{id:'note',note:'synthetic note'}])],
    ['unrelated.preference','keep']]);
  return {get length(){return rows.size;},key:index=>[...rows.keys()][index]??null,
    getItem:key=>rows.get(key)??null,setItem:(key,value)=>rows.set(key,value),removeItem:key=>rows.delete(key)};
}

function create({locks, navigator=true}={}){
  const root={localStorage:storageFixture(),dispatchEvent(){}};
  if(navigator)root.navigator=locks===undefined?{}:{locks};
  const context=vm.createContext({window:root,indexedDB:indexedDBFixture(),crypto:webcrypto,TextEncoder,
    CustomEvent:class{constructor(name,options){this.type=name;this.detail=options.detail;}}});
  vm.runInContext(recordsSource,context);vm.runInContext(dbSource,context);
  return {root,db:root.BookAILocalDB,native:root.localStorage};
}

test('init asks for a differently named lock once, waits for it, and never waits on NAME',async()=>{
  const calls=[];
  let release;
  const gate=new Promise(resolve=>{release=resolve;});
  let finished=false;
  const locks={request(name,options,callback){
    if(typeof options==='function'){callback=options;options={};}
    calls.push({name,mode:options.mode||'exclusive'});
    if(name===LOCK+'-ready')return gate.then(()=>callback());
    return Promise.resolve().then(()=>callback());
  }};
  const h=create({locks});
  const initializing=h.db.init(h.native).then(()=>{finished=true;});
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(calls,[{name:LOCK+'-ready',mode:'exclusive'}],'warm-up must be the first lock request');
  assert.equal(finished,false,'init must wait for the warm-up lock to finish');
  release();
  await initializing;
  assert.equal(finished,true);
  assert.equal(calls.filter(call=>call.name===LOCK).length,0,'init must not wait on NAME');
});

test('missing, rejected, or throwing locks still let the app open',async()=>{
  const variants=[
    {navigator:false},
    {navigator:true,locks:undefined},
    {locks:{request(){return Promise.reject(Error('lock_failed'));}}},
    {locks:{request(){throw Error('lock_throw');}}},
  ];
  for(const variant of variants){
    const h=create(variant);
    await h.db.init(h.native);
    assert.equal(await h.db.get('storymemory.userMemories.v1'),JSON.stringify([{id:'note',note:'synthetic note'}]));
  }
});

test('shared saves and exclusive account switches keep their NAME queue order',async()=>{
  const calls=[];
  const locks={request(name,options,callback){
    if(typeof options==='function'){callback=options;options={};}
    calls.push({name,mode:options.mode||'exclusive'});
    return Promise.resolve().then(()=>callback());
  }};
  const h=create({locks});
  await h.db.init(h.native);
  calls.length=0;
  h.root.BookAIStorage.setItem('storymemory.userMemories.v1',JSON.stringify([{id:'note'}]));
  const switching=h.db.bindAccount('sub_fixture');
  await switching;
  await h.db.flush();
  assert.deepEqual(calls.slice(0,2),[
    {name:LOCK,mode:'shared'},
    {name:LOCK,mode:'exclusive'},
  ]);
});
