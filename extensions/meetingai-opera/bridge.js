"use strict";

if(["http://meetingai.localhost:8765","https://meetingai.example.test"].includes(location.origin)){
  async function refresh(){
    try{
      const presence=await chrome.runtime.sendMessage({kind:"meetingai-read-presence"});
      if(presence)window.postMessage({kind:"meetingai-opera-presence",...presence},location.origin);
    }catch{}
  }
  refresh();
  setInterval(refresh,3000);
  document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh();});
}
