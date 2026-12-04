"use strict";

const trustedApp=new Set(["http://meetingai.localhost:8765","https://meetingai.example.test"]);
const teamsSites=new Set(["teams.microsoft.com","teams.live.com","teams.cloud.microsoft"]);
const ttl=180000;

async function resolveMessage(message,sender){
  if(sender.frameId!==0||!sender.url||!Number.isInteger(sender.tab?.id))return null;
  const url=new URL(sender.url);
  const enabled=(await chrome.storage.local.get("enabled")).enabled===true;
  if(message?.kind==="meetingai-presence"){
    const provider=url.protocol==="https:"&&url.hostname==="meet.google.com"?"meet"
      :url.protocol==="https:"&&teamsSites.has(url.hostname)?"teams":null;
    if(!provider||message.provider!==provider)return null;
    const name="call:"+sender.tab.id;
    if(!enabled||message.key===null){
      await chrome.storage.session.remove(name);
      return null;
    }
    if(typeof message.key!=="string"||!/^[a-z0-9_@.:-]{0,240}$/.test(message.key))return null;
    await chrome.storage.session.set({[name]:{provider,key:message.key,seen:Date.now()}});
    return null;
  }
  if(message?.kind!=="meetingai-read-presence"||!trustedApp.has(url.origin))return null;
  if(!enabled)return {enabled:false,calls:[]};
  const all=await chrome.storage.session.get();
  const expired=[], calls=[];
  for(const [name,entry] of Object.entries(all)){
    if(!name.startsWith("call:"))continue;
    if(Date.now()-entry.seen>ttl)expired.push(name);
    else calls.push({provider:entry.provider,key:entry.key});
  }
  if(expired.length)await chrome.storage.session.remove(expired);
  return {enabled:true,calls};
}

chrome.runtime.onMessage.addListener((message,sender,respond)=>{
  resolveMessage(message,sender).then(respond,()=>respond(null));
  return true;
});
chrome.tabs.onRemoved.addListener(id=>chrome.storage.session.remove("call:"+id).catch(()=>{}));
chrome.tabs.onUpdated.addListener((id,change)=>{
  if(change.status==="loading")chrome.storage.session.remove("call:"+id).catch(()=>{});
});
chrome.storage.onChanged.addListener((changes,area)=>{
  if(area==="local"&&changes.enabled?.newValue!==true&&changes.enabled)chrome.storage.session.clear().catch(()=>{});
});
