"use strict";

function meetingKey(location, provider) {
  let path;
  try { path=decodeURIComponent(location.pathname); }
  catch { return ""; }
  if(provider==="meet")return path.match(/^\/([a-z]{3}-[a-z]{4}-[a-z]{3})(?:\/|$)/i)?.[1].toLowerCase()||"";
  return path.match(/^\/(?:meet\/([A-Za-z0-9_-]{4,140})|l\/meetup-join\/(19:meeting_[A-Za-z0-9_@.:-]{8,230})\/0)(?:\/|$)/i)
    ?.slice(1).find(Boolean)?.toLowerCase()||"";
}

function meetingActive(document, provider) {
  const controls=provider==="meet"
    ? '[aria-label],[data-tooltip]'
    : '[data-tid="call-hangup"],[data-tid="hangup-button"],[aria-label]';
  for(const button of document.querySelectorAll(controls)){
    if(!button.matches('button,[role="button"]')||button.disabled||button.getAttribute("aria-disabled")==="true"
       ||button.closest('[aria-hidden="true"]')||!button.getClientRects().length)continue;
    const tid=button.getAttribute("data-tid");
    if(provider==="teams"&&["call-hangup","hangup-button"].includes(tid))return true;
    const label=(button.getAttribute("aria-label")||button.getAttribute("data-tooltip")||"").trim();
    if(/^(leave (?:the )?(?:call|meeting)|hang up|salir de la (?:llamada|reuni[oó]n)|abandonar (?:la )?(?:llamada|reuni[oó]n)|colgar)(?:[.!]|\s*\(.+\))?$/i.test(label))return true;
  }
  return false;
}

if(typeof module!=="undefined")module.exports={meetingKey,meetingActive};
if(typeof chrome!=="undefined"&&chrome.runtime&&typeof document!=="undefined"){
  const provider=location.hostname==="meet.google.com"?"meet":"teams";
  let enabled=false, current=null, sentAt=0, timer;
  function detect(){
    const key=enabled&&meetingActive(document,provider)?meetingKey(location,provider):null;
    const now=Date.now();
    if(key===current&&(key===null||now-sentAt<12000))return;
    current=key;
    sentAt=now;
    chrome.runtime.sendMessage({kind:"meetingai-presence",provider,key}).catch(()=>{});
  }
  function schedule(){
    if(timer)return;
    timer=setTimeout(()=>{timer=null;detect();},700);
  }
  const observer=new MutationObserver(schedule);
  function configure(value){
    enabled=value===true;
    observer.disconnect();
    if(enabled)observer.observe(document.documentElement,{
      subtree:true,childList:true,attributes:true,attributeFilter:["aria-label","aria-hidden","disabled","data-tid"]
    });
    detect();
  }
  chrome.storage.local.get("enabled").then(value=>configure(value.enabled)).catch(()=>{});
  chrome.storage.onChanged.addListener((changes,area)=>{
    if(area==="local"&&changes.enabled)configure(changes.enabled.newValue);
  });
  setInterval(()=>{if(enabled)detect();},12000);
  document.addEventListener("visibilitychange",()=>{if(enabled)schedule();});
}
