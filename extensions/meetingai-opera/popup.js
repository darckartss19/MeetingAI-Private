"use strict";
const toggle=document.getElementById("enabled");
const feedback=document.getElementById("feedback");
chrome.storage.local.get("enabled").then(({enabled})=>{
  toggle.checked=enabled===true;
  toggle.disabled=false;
}).catch(()=>{feedback.textContent="No se pudo abrir la configuración.";});
toggle.addEventListener("change",async()=>{
  toggle.disabled=true;
  try{
    await chrome.storage.local.set({enabled:toggle.checked});
    feedback.textContent=toggle.checked?"Detección activada.":"Detección pausada.";
  }catch{
    toggle.checked=!toggle.checked;
    feedback.textContent="No se pudo guardar la configuración.";
  }finally{toggle.disabled=false;}
});
