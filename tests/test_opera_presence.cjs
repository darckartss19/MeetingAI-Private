"use strict";
const {test}=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const vm=require("node:vm");
const directory=path.join(__dirname,"../extensions/meetingai-opera");
const {meetingKey,meetingActive}=require(path.join(directory,"presence.js"));

function documentWith(attributes, options={}){
  return {querySelectorAll:()=>[{
    matches:()=>true,
    disabled:options.disabled,
    getAttribute:name=>attributes[name],
    closest:()=>options.excluded,
    getClientRects:()=>options.hidden?[]:[{}]
  }]};
}

test("ignora la sala de espera y los controles que no están disponibles",()=>{
  assert.equal(meetingActive(documentWith({"aria-label":"Solicitar unirse"}),"meet"),false);
  assert.equal(meetingActive(documentWith({"aria-label":"Leave call"},{hidden:true}),"meet"),false);
  assert.equal(meetingActive(documentWith({"data-tid":"call-hangup"},{disabled:true}),"teams"),false);
  assert.equal(meetingActive(documentWith({"aria-label":"Salir de la llamada"}),"meet"),true);
  assert.equal(meetingActive(documentWith({"data-tid":"call-hangup"}),"teams"),true);
});

test("identifica la reunión sin incluir parámetros privados",()=>{
  assert.equal(meetingKey(new URL("https://meet.google.com/abc-defg-hij?authuser=1"),"meet"),"abc-defg-hij");
  assert.equal(meetingKey(new URL("https://teams.microsoft.com/meet/0123456789?p=secret"),"teams"),"0123456789");
  assert.equal(meetingKey(new URL("https://teams.microsoft.com/v2/"),"teams"),"");
});

test("el estado solo sale hacia MeetingAI y se limpia al cerrar la llamada",async()=>{
  let enabled=false;
  const data={}, ignore={addListener(){}};
  let messageHandler;
  const chrome={
    runtime:{onMessage:{addListener(handler){messageHandler=handler;}}},
    tabs:{onRemoved:ignore,onUpdated:ignore},
    storage:{onChanged:ignore,local:{get:async()=>({enabled})},session:{
      get:async()=>({...data}),
      set:async value=>Object.assign(data,value),
      remove:async value=>{for(const key of [value].flat())delete data[key];}
    }}
  };
  vm.runInNewContext(fs.readFileSync(path.join(directory,"worker.js"),"utf8"),{chrome,URL});
  const send=(url,info)=>new Promise(resolve=>messageHandler(info,{url,frameId:0,tab:{id:9}},resolve));
  const meet="https://meet.google.com/abc-defg-hij";
  const web="https://meetingai.example.test";
  const read={kind:"meetingai-read-presence"};
  const joined={kind:"meetingai-presence",provider:"meet",key:"abc-defg-hij"};
  await send(meet,joined);
  assert.equal((await send(web,read)).calls.length,0);
  enabled=true;
  await send(meet,joined);
  assert.equal(await send("https://example.test",read),null);
  const reported=(await send(web,read)).calls[0];
  assert.equal(reported.provider,"meet");
  assert.equal(reported.key,"abc-defg-hij");
  await send(meet,{...joined,key:null});
  assert.equal((await send(web,read)).calls.length,0);
});
