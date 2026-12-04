"use strict";
const $ = (id) => document.getElementById(id);
const fragment = new URLSearchParams(location.hash.slice(1)).get("key");
if (fragment && /^[A-Za-z0-9_-]{43}$/.test(fragment)) {
  sessionStorage.setItem("meetingai.local.key", fragment);
  history.replaceState(null, "", location.pathname + location.search);
}
const key = sessionStorage.getItem("meetingai.local.key") || "";
let selected = null, current = null, busy = false, panel = "transcript", audioUrl = null;
let edits = {}, minuteDirty = false, recording = null, localSession = null, workState = null;
let meetingItems = [];
const states = {imported:"Importada", completed:"Transcrita", running:"En proceso", failed:"Error", cancelled:"Cancelada", interrupted:"Interrumpida"};
const sections = {temas:"Temas", acuerdos:"Acuerdos confirmados", propuestas:"Propuestas", tareas:"Tareas confirmadas", seguimientos:"Seguimiento"};
const date = (value) => value ? new Date(value).toLocaleString("es", {dateStyle:"medium",timeStyle:"short"}) : "";
const timestamp = (ms) => Math.floor(ms / 60000) + ":" + String(Math.floor(ms / 1000)%60).padStart(2,"0");
const searchText = (value) => value.normalize("NFD").replace(/\p{M}/gu,"").toLowerCase().trim();

const themeOptions=[...document.querySelectorAll("[data-theme-option]")];
function setTheme(theme, remember=false){
  const selectedTheme=themeOptions.find(option=>option.dataset.themeOption===theme)||themeOptions[0];
  document.documentElement.dataset.theme=selectedTheme.dataset.themeOption;
  for(const option of themeOptions)option.setAttribute("aria-pressed",String(option===selectedTheme));
  if(remember){
    try{localStorage.setItem("meetingai.theme",selectedTheme.dataset.themeOption);}catch{}
  }
}
let savedTheme;
try{savedTheme=localStorage.getItem("meetingai.theme");}catch{}
setTheme(savedTheme==="light"?"alabaster":savedTheme);
$("theme").onclick=()=>$("theme-dialog").showModal();
for(const option of themeOptions)option.onclick=()=>setTheme(option.dataset.themeOption,true);

function node(tag, value, cls) {
  const element = document.createElement(tag);
  if (value !== undefined) element.textContent = value;
  if (cls) element.className = cls;
  return element;
}
function button(label, action) {
  const element = node("button", label);
  element.type = "button";
  element.addEventListener("click", action);
  return element;
}
function status(message, error=false) {
  $("status").textContent = message;
  $("status").hidden = !message;
  $("status").classList.toggle("error", error);
}
async function request(path, data, options={}) {
  const headers = {"X-MeetingAI-Key":key,...options.headers};
  const init = {headers, cache:"no-store"};
  if (data !== undefined) {
    init.method = "POST";
    headers["Content-Type"] = options.raw ? "application/octet-stream" : "application/json";
    init.body = options.raw ? data : JSON.stringify(data);
  }
  const response = await fetch(path, init);
  if (!response.ok) {
    const answer = await response.json().catch(() => ({}));
    throw new Error(typeof answer.detail === "string" ? answer.detail : "Falló la operación local.");
  }
  return options.blob ? response.blob() : response.json();
}
async function run(message, operation) {
  if (busy) return;
  busy = true;
  status(message);
  try { await operation(); } catch (error) { status(error.message, true); }
  finally { busy = false; }
}
const changed = () => Object.keys(edits).length > 0 || minuteDirty;
const endpoint = (action="") => "/api/meetings/" + selected + (action ? "/" + action : "");
async function refresh() {
  meetingItems = await request("/api/meetings");
  renderLibrary();
  await refreshPendingAudio().catch(()=>{});
}
const capturePath=(id,action="")=>"/api/browser-captures"+(id?"/"+id:"")+(action?"/"+action:"");
async function refreshPendingAudio(){
  const captures=await request(capturePath());
  const list=$("pending-audio-list");
  $("pending-audio").hidden=!captures.length;
  list.replaceChildren();
  for(const capture of captures){
    const row=node("li"), controls=node("div",undefined,"row");
    row.append(node("strong",capture.title),node("div",date(capture.created),"muted"));
    controls.append(button("Recuperar",()=>run("Recuperando audio de Windows…",async()=>{
      if(!confirm("¿Recuperar el audio ya recibido? Detén primero la grabación si sigue abierta en otro equipo."))return;
      selected=(await request(capturePath(capture.id,"save"),{})).id;
      workState=null;showPage("meetings");await load();status("Grabación recuperada.");
    })),button("Descartar",()=>run("",async()=>{
      if(!confirm("¿Descartar definitivamente el audio pendiente?"))return;
      await request(capturePath(capture.id,"discard"),{});
      await refreshPendingAudio();status("Grabación descartada.");
    })));
    row.append(controls);list.append(row);
  }
}
function renderLibrary() {
  const query=searchText($("meeting-search").value);
  const meetings=meetingItems.filter(item=>searchText(item.title).includes(query));
  const list = $("meeting-list");
  list.replaceChildren();
  if (!meetings.length) list.append(node("li", query?"No hay reuniones con ese título.":"Importa o graba una reunión.", "muted"));
  for (const item of meetings) {
    const row = node("li");
    const open = button("", () => run("", async () => {
      if (changed() && !confirm("¿Descartar los cambios sin guardar?")) return;
      selected = item.id; workState = null;
      await load();
    }));
    open.append(node("span", item.title, "list-title"), node("span", (states[item.status] || item.status) + " · " + date(item.created_at), "list-meta"));
    open.setAttribute("aria-current", String(item.id === selected));
    row.append(open); list.append(row);
  }
}
$("meeting-search").addEventListener("input",renderLibrary);
async function load() {
  if(current?.meeting.id!==selected)$("segment-search").value="";
  current = await request(endpoint());
  edits = {};
  minuteDirty = false;
  $("meeting-title").textContent = current.meeting.title;
  $("meeting-date").textContent = date(current.meeting.created_at) + (current.transcript ? " · Idioma " + current.transcript.language : "");
  $("panels").hidden = false;
  $("transcribe").hidden = !current.meeting.media_name;
  $("target").value = current.transcript?.language === "en" ? "es" : "en";
  clearAudio();
  renderSegments(); renderMinute(); renderParticipants();
  await updateWork();
  $("translation-list").replaceChildren();
  if (panel === "translation") await showTranslation();
  await refresh();
}
async function updateWork() {
  if (!selected) return;
  const id = selected, previous = workState;
  const data = await request(endpoint("work"));
  if (id !== selected) return;
  workState = data.status;
  $("work-progress").hidden = workState !== "running";
  $("cancel").hidden = workState !== "running";
  $("transcribe").disabled = workState === "running";
  $("work-status").textContent = ({
    imported: "Archivo guardado. Puedes iniciar la transcripción.",
    running: "Whisper está trabajando en la PC de Windows.",
    completed: "Transcripción guardada.",
    failed: "La transcripción falló. Puedes volver a intentarlo.",
    cancelled: "Transcripción cancelada. Se conservó el archivo original.",
    interrupted: "El proceso se interrumpió. Puedes reintentarlo desde esta reunión."
  })[workState] || "";
  if (previous === "running" && workState !== "running" && !busy && !changed())
    await load();
}

function clearAudio() {
  const player = $("player");
  player.pause();
  player.removeAttribute("src");
  player.hidden = true;
  if (audioUrl) URL.revokeObjectURL(audioUrl);
  audioUrl = null;
}
function renderSegments() {
  const list = $("segments");
  list.replaceChildren();
  $("save-transcript").hidden = !Object.keys(edits).length;
  for (const segment of current.transcript?.segments || []) {
    const item = node("li",undefined,"segment-entry"), line = node("div", undefined, "row segment-head");
    const hear = button("Escuchar", () => run("Preparando el audio…", async () => {
      clearAudio();
      audioUrl = URL.createObjectURL(await request(endpoint("audio/" + segment.id), undefined, {blob:true}));
      $("player").src = audioUrl;
      $("player").hidden = false;
      status("Audio del segmento listo.");
    }));
    line.append(node("time", timestamp(segment.start_ms)));
    if(current.meeting.media_name) line.append(hear);
    const text = node("textarea"); text.value = segment.text; text.maxLength = 12000;
    text.setAttribute("aria-label", "Texto del segmento " + segment.id);
    text.addEventListener("input", () => {
      if (text.value === segment.text) delete edits[segment.id]; else edits[segment.id] = text.value;
      $("save-transcript").hidden = !Object.keys(edits).length;
    });
    item.append(line, text); list.append(item);
  }
  $("segment-filter").hidden=!list.children.length;
  filterSegments();
  if (!list.children.length) list.append(node("li", "Todavía no hay segmentos."));
}
function filterSegments(){
  const query=searchText($("segment-search").value), entries=$("segments").querySelectorAll(".segment-entry");
  let count=0;
  for(const item of entries){
    item.hidden=!searchText(item.querySelector("textarea").value).includes(query);
    if(!item.hidden)count++;
  }
  const summary=$("segment-matches");
  summary.hidden=!query;
  summary.textContent=count===1?"1 segmento coincide":count+" segmentos coinciden";
}
$("segment-search").addEventListener("input",filterSegments);
async function showTranslation() {
  const data = current?.transcript ? await request(endpoint("translation/" + $("target").value)) : null;
  const list = $("translation-list"); list.replaceChildren();
  if (!data) list.append(node("li", "Aún no hay traducción guardada."));
  else for (const segment of data.segments) {
    const li = node("li");
    li.append(node("time", timestamp(segment.start_ms)), document.createTextNode("  " + segment.text));
    list.append(li);
  }
}
function field(parent, label, value, editable, update, multiple=false) {
  if (!editable) {if (value) parent.append(node("p", label + " · " + value)); return;}
  const wrapper = node("label", label);
  const control = node(multiple ? "textarea" : "input");
  control.value = value || ""; control.maxLength = 12000;
  if(label==="Responsable" || label==="Fecha") control.placeholder="Pendiente de confirmar";
  control.addEventListener("input", () => { minuteDirty = true; update(control.value); });
  wrapper.append(control); parent.append(wrapper);
}
function renderMinute() {
  const minute = current.minute, content = $("minute-content");
  const draft = minute?.status === "draft";
  $("approve").hidden = $("save-draft").hidden = !draft;
  $("exports").hidden = minute?.status !== "approved";
  $("minute-status").textContent = !minute ? "Todavía no hay minuta." : ({draft:"Borrador. Verifica las citas antes de aprobar.",approved:"Minuta aprobada.",obsolete:"La transcripción cambió. Genera un borrador para la revisión actual."})[minute.status];
  content.replaceChildren();
  if (!minute) return;
  field(content, "Resumen", minute.content.resumen, draft, (v) => {minute.content.resumen = v;}, true);
  for (const [key, title] of Object.entries(sections)) {
    const group = node("section", undefined, "minute-section"); group.append(node("h3", title));
    for (const [index, item] of minute.content[key].entries()) {
      const row = node("div", undefined, "minute-item");
      field(row,"Descripción",item.texto,draft,(v)=>{item.texto=v;},true);
      field(row,"Responsable",item.responsable,draft,(v)=>{item.responsable=v.trim()||null;});
      field(row,"Fecha",item.fecha,draft,(v)=>{item.fecha=v.trim()||null;});
      for (const ref of item.evidencia) {
        if (draft) {
          const pick = node("select"); pick.setAttribute("aria-label","Segmento citado");
          for (const segment of current.transcript.segments) {
            const choice = node("option", "Segmento " + segment.id); choice.value = segment.id; pick.append(choice);
          }
          pick.value = ref.segmento;
          pick.addEventListener("change", () => {
            ref.segmento = Number(pick.value);
            ref.cita = current.transcript.segments.find((s)=>s.id===ref.segmento).text;
            minuteDirty = true; renderMinute();
          });
          row.append(pick); field(row,"Cita literal",ref.cita,true,(v)=>{ref.cita=v;},true);
        } else { row.append(node("p","Segmento " + ref.segmento + " · " + ref.cita,"citation")); }
      }
      if (draft) row.append(button("Retirar",()=>{minute.content[key].splice(index,1);minuteDirty=true;renderMinute();}));
      group.append(row);
    }
    if (draft && current.transcript?.segments.length) group.append(button("Añadir", () => {
      const first = current.transcript.segments[0];
      minute.content[key].push({texto:"",responsable:null,fecha:null,evidencia:[{segmento:first.id,cita:first.text}]});
      minuteDirty=true;renderMinute();
    }));
    content.append(group);
  }
}
function renderParticipants() {
  const list = $("people"); list.replaceChildren();
  for (const person of current.participants) {
    const li = node("li",undefined,"row");
    li.append(node("span",[person.name, person.role, person.email].filter(Boolean).join(" · ")));
    li.append(button("Retirar",()=>run("",async()=>{
      await request(endpoint("remove-participant"),{participant:person.id});
      current.participants=(await request(endpoint())).participants; renderParticipants();
    })));
    list.append(li);
  }
}
function showText(title, text) {
  $("text-heading").textContent=title;
  $("text-body").textContent=text;
  $("text-dialog").showModal();
}
function showPage(name) {
  $("meetings").hidden = name!=="meetings"; $("calendar").hidden = name!=="calendar";
  $("meeting-actions").hidden = name!=="meetings";
  $("page-title").textContent = name==="meetings" ? "Reuniones" : "Calendario";
  for (const page of ["meetings","calendar"]) $("nav-"+page).classList.toggle("active",page===name);
}
for (const tab of document.querySelectorAll("[data-panel]")) tab.addEventListener("click", () => run("",async()=>{
  panel=tab.dataset.panel;
  for (const other of document.querySelectorAll("[data-panel]")) {
    other.setAttribute("aria-pressed",String(other.dataset.panel===panel));
    $("panel-"+other.dataset.panel).hidden=other.dataset.panel!==panel;
  }
  if(panel==="translation") await showTranslation();
}));
document.querySelector('[data-panel="transcript"]').setAttribute("aria-pressed","true");
$("focus-minute").onclick=()=>$("minute-heading").focus();
for (const close of document.querySelectorAll("[data-close]")) close.addEventListener("click",() => $(close.dataset.close).close());

async function saveMedia(file,title,extension,onSaved) {
  const query = new URLSearchParams({extension});
  const answer=await request("/api/import?"+query,file,{raw:true,headers:{"X-MeetingAI-Title":encodeURIComponent(title)}});
  onSaved?.();
  selected=answer.id; workState=null;
  await load();
  status("Grabación guardada en esta PC.");
}
$("nav-meetings").onclick=()=>{if(localSession)showPage("meetings");};
$("nav-calendar").onclick=()=>{if(localSession)run("",async()=>{showPage("calendar");await calendar();});};
$("import").onclick=()=>{if(!busy&&(!changed()||confirm("¿Descartar los cambios sin guardar?"))) $("import-dialog").showModal();};
$("import-form").onsubmit=(event)=>{
  event.preventDefault();
  const values=new FormData(event.currentTarget), file=values.get("file");
  const extension="."+file.name.split(".").pop().toLowerCase();
  $("import-dialog").close();
  run("Guardando archivo…",()=>saveMedia(file, values.get("title"), extension));
};
$("transcribe").onclick=()=>run("Transcribiendo en esta PC…",async()=>{
  if(changed()) throw new Error("Guarda los cambios antes de transcribir.");
  $("cancel").hidden=false;$("work-progress").hidden=false;
  try {await request(endpoint("transcribe"),{language:$("language").value});await load();status("Transcripción guardada.");}
  finally {await updateWork();}
});
$("cancel").onclick=async()=>{try{await request(endpoint("cancel"),{});status("Cancelación solicitada.");}catch(error){status(error.message,true);}};
$("save-transcript").onclick=()=>run("Guardando correcciones…",async()=>{
  if(minuteDirty) throw new Error("Guarda primero el borrador de minuta.");
  await request(endpoint("edit"),{revision:current.transcript.id,edits});await load();status("Revisión guardada.");
});
$("target").onchange=()=>run("",showTranslation);
$("translate").onclick=()=>run("Traduciendo con Ollama local…",async()=>{
  if(!current.transcript||Object.keys(edits).length) throw new Error("Transcribe y guarda los cambios antes de traducir.");
  await request(endpoint("translate"),{language:$("target").value});await showTranslation();status("Traducción guardada.");
});
$("generate").onclick=()=>run("Generando minuta con Ollama local…",async()=>{
  if(!current.transcript||changed()) throw new Error("Transcribe y guarda los cambios antes de generar.");
  current.minute=await request(endpoint("minute"),{}); renderMinute(); status("Borrador listo para revisar.");
});
async function saveMinute(approve) {
  if(approve && Object.keys(edits).length) throw new Error("Guarda las correcciones antes de aprobar.");
  if(approve && !confirm("¿Verificaste responsables, fechas y acuerdos contra sus citas?")) {status("");return;}
  current.minute=await request(endpoint(approve?"approve":"draft"),{revision:current.minute.id,content:current.minute.content});
  minuteDirty=false;renderMinute();status(approve?"Minuta aprobada.":"Borrador guardado.");
}
$("approve").onclick=()=>run("Validando…",()=>saveMinute(true));
$("save-draft").onclick=()=>run("Validando…",()=>saveMinute(false));
function showHistory(title, rows, read) {
  const select = $("history-select");
  $("history-heading").textContent = title;
  select.replaceChildren();
  for (const [i,row] of rows.entries()){
    const option=node("option",date(row.created_at)+" · "+row.id.slice(0,8)+(row.status?" · "+(row.status==="approved"?"Aprobada":"Borrador"):""));
    option.value=String(i); select.append(option);
  }
  select.disabled=!rows.length;
  $("history-text").textContent=rows.length ? "Cargando revisión…" : "Aún no hay revisiones guardadas.";
  $("history-dialog").showModal();
  let sequence=0;
  async function render(){
    const choice=rows[Number(select.value)], requestId=++sequence;
    if(!choice)return;
    try{
      const text=await read(choice);
      if(requestId===sequence) $("history-text").textContent=text;
    }catch(error){if(requestId===sequence) $("history-text").textContent=error.message;}
  }
  select.onchange=render; void render();
}
$("transcript-history").onclick=()=>run("",async()=>{
  const base=endpoint("transcripts"), rows=await request(base);
  showHistory("Revisiones de transcripción",rows,async(row)=>{
    const revision=await request(base+"/"+row.id);
    return revision.segments.map(part=>timestamp(part.start_ms)+"  "+part.text).join("\n\n");
  });
});
$("history").onclick=()=>run("",async()=>{
  const base=endpoint("history"), rows=await request(base);
  showHistory("Revisiones de minuta",rows,async(meta)=>{
    const row=await request(base+"/"+meta.id);
    const lines=["Resumen",row.content.resumen];
    for(const [key,title] of Object.entries(sections)){
      lines.push("",title);
      for(const item of row.content[key]){
        lines.push([item.texto,item.responsable,item.fecha].filter(Boolean).join(" · "));
        for(const ref of item.evidencia) lines.push("  Segmento "+ref.segmento+" · "+ref.cita);
      }
    }
    return lines.join("\n");
  });
});
for (const control of document.querySelectorAll("[data-export]")) control.onclick=()=>run("Preparando archivo…",async()=>{
  const data=await request(endpoint("download/"+control.dataset.export),{revision:current.minute.id});
  status("Guardado en " + data.path);
});
$("people-form").onsubmit=(event)=>{
  event.preventDefault();
  const form=event.currentTarget, values=Object.fromEntries(new FormData(form));
  run("Guardando participante…",async()=>{
    current.participants.push(await request(endpoint("participant"),values)); form.reset();renderParticipants();status("Participante guardado.");
  });
};
$("email").onclick=()=>run("",async()=>{
  const data=await request(endpoint("email"),{});
  showText("Borrador de correo","Para · "+data.recipient_suggestions.join(", ")+"\nAsunto · "+data.subject+"\n\n"+data.body);
});
$("delete").onclick=()=>run("",async()=>{
  if(!confirm("¿Borrar la copia local de esta reunión y sus derivados? Los respaldos previos conservan su propia retención."))return;
  await request(endpoint("delete"),{confirm:selected});
  selected=null; current=null; edits={};minuteDirty=false;clearAudio();
  $("panels").hidden=true;$("meeting-title").textContent="Selecciona una reunión";$("meeting-date").textContent="";
  await refresh();status("Reunión borrada del almacén.");
});
$("health").onclick=()=>run("",async()=>{
  const info=await request("/api/health"), gb=(n)=>(n/2**30).toFixed(1)+" GiB";
  showText("Estado del equipo",["CPU · "+info.cpu_percent+" %","RAM libre · "+gb(info.ram_available_bytes),
    "Disco libre · "+gb(info.free_bytes),"Ollama · "+(info.ollama_ready?"disponible":"no disponible"),
    "Whisper · "+(info.whisper_cache_present?"caché local":"caché ausente"),"Almacén · "+info.data_root].join("\n"));
});
$("backup").onclick=()=>run("Creando respaldo…",async()=>status("Respaldo guardado en "+(await request("/api/backup",{})).path));
$("restore").onclick=()=>{if(!busy)$("backup-file").click();};
$("backup-file").onchange=()=>{
  const file=$("backup-file").files[0];
  if(file)run("Restaurando en otra carpeta…",async()=>status("Copia recuperada en "+(await request("/api/restore",file,{raw:true})).path));
  $("backup-file").value="";
};

let recordTab=false;
function openRecording(tabMode, title="") {
  if(!busy&&(!changed()||confirm("¿Descartar los cambios sin guardar?"))){
    recordTab=tabMode;
    $("record-form").reset();
    $("record-form").elements.title.value=title;
    $("record-heading").textContent=tabMode?"Grabar Teams o Meet":"Grabar micrófono";
    $("record-tab-options").hidden=!tabMode;
    $("record-start").textContent=title?"Ya entré · Elegir pestaña":tabMode?"Elegir pestaña":"Empezar";
    $("record-status").textContent="Captura apagada.";
    $("record-dialog").showModal();
  }
}
$("record").onclick=()=>openRecording(false);
$("record-tab").onclick=()=>openRecording(true);

function releaseRecording(tracks,context) {
  for(const track of tracks)track.stop();
  if(context&&context.state!=="closed")context.close().catch(()=>{});
}
function resetRecording() {
  recording=null;
  $("record-start").hidden=false;
  $("record-start").disabled=false;
  $("record-close").disabled=false;
  $("record-close").textContent="Cerrar";
  $("record-pause").hidden=true;
  $("record-stop").hidden=true;
  $("record-stop").textContent="Detener y guardar";
  $("record-levels").hidden=true;
  $("record-checkpoint").hidden=true;
}
function flushCapture(session){
  if(!session.id||session.cancelled)return Promise.resolve(false);
  if(session.flushing)return session.flushing;
  session.flushing=(async()=>{
    try{
      while(!session.cancelled&&session.sent<session.chunks.length){
        await request(capturePath(session.id,"parts/"+session.sent),session.chunks[session.sent],{raw:true});
        session.sent++;
      }
      if(recording===session)$("record-checkpoint").textContent="Audio recibido en Windows. Se puede recuperar si se cierra la pestaña.";
      return !session.cancelled;
    }catch{
      if(recording===session)$("record-checkpoint").textContent="Envío pendiente. MeetingAI volverá a intentar al recibir audio o al guardar.";
      return false;
    }
  })().finally(()=>{session.flushing=null;});
  return session.flushing;
}
async function discardCheckpoint(session){
  if(!session.id)return;
  try{await request(capturePath(session.id,"discard"),{});}
  catch{status("No se pudo borrar la copia pendiente de Windows. Revisa Grabaciones pendientes.",true);}
  await refreshPendingAudio().catch(()=>{});
}
function discardRecording() {
  if($("record-close").disabled)return;
  if(recording&&!confirm("¿Descartar el audio de esta grabación?"))return;
  if(recording){
    recording.cancelled=true;
    releaseRecording(recording.tracks,recording.context);
    if(recording.recorder.state!=="inactive")recording.recorder.stop();
    discardCheckpoint(recording);
    resetRecording();
  }
  $("record-dialog").close();
}
$("record-close").onclick=discardRecording;
$("record-dialog").addEventListener("cancel",(event)=>{event.preventDefault();discardRecording();});
window.addEventListener("beforeunload",(event)=>{
  if(!recording)return;
  event.preventDefault();
  event.returnValue="";
});
$("record-form").onsubmit=async(event)=>{
  event.preventDefault();
  if(recording||$("record-start").disabled)return;
  const form=new FormData(event.currentTarget), title=form.get("title");
  const tabMode=recordTab, withMic=!tabMode||form.has("microphone");
  const sources=[], analysers=[];
  $("record-start").disabled=true;$("record-close").disabled=true;
  let context, stream;
  try{
    if(!window.isSecureContext)throw new Error("Para grabar desde otro equipo, abre MeetingAI por HTTPS. También puedes importar un audio desde aquí.");
    const media=navigator.mediaDevices;
    if(typeof MediaRecorder==="undefined"||(withMic&&!media?.getUserMedia))throw new Error("Este navegador no permite grabar aquí.");
    if(tabMode){
      if(!media?.getDisplayMedia)throw new Error("Este navegador no permite compartir una pestaña con audio. Usa MeetingAI de escritorio en Windows.");
      context=new AudioContext();
      context.resume().catch(()=>{});
      const display=await media.getDisplayMedia({
        video:{displaySurface:"browser"}, audio:{suppressLocalAudioPlayback:false},
        systemAudio:"exclude", monitorTypeSurfaces:"exclude", surfaceSwitching:"exclude", selfBrowserSurface:"exclude"
      });
      sources.push(display);
      if(display.getVideoTracks()[0]?.getSettings().displaySurface!=="browser"||!display.getAudioTracks().length){
        throw new Error("Elige la pestaña de la reunión y marca Compartir audio de la pestaña.");
      }
    }
    if(withMic)sources.push(await media.getUserMedia({audio:true,video:false}));
    if(context){
      const destination=context.createMediaStreamDestination();
      for(const source of sources){
        const gain=context.createGain();
        const analyser=context.createAnalyser();
        analyser.fftSize=256;
        analysers.push(analyser);
        gain.gain.value=1/sources.length;
        context.createMediaStreamSource(new MediaStream(source.getAudioTracks())).connect(analyser).connect(gain).connect(destination);
      }
      await context.resume();
      stream=destination.stream;
    }else{
      stream=new MediaStream(sources[0].getAudioTracks());
    }
    const sourceTracks=sources.flatMap(source=>source.getTracks());
    if(sourceTracks.some(track=>track.readyState==="ended"))throw new Error("La pestaña o el micrófono dejó de estar disponible.");
    const formats=[["audio/webm;codecs=opus",".webm"],["audio/ogg;codecs=opus",".ogg"],["audio/mp4",".mp4"]];
    const format=formats.find(([type])=>MediaRecorder.isTypeSupported(type));
    if(!format)throw new Error("El navegador no ofrece un formato de grabación compatible.");
    const [type, extension]=format;
    const recorder=new MediaRecorder(stream,{mimeType:type}), chunks=[];
    const tracks=[...new Set([...sourceTracks,...stream.getTracks()])];
    const checkpoint=await request(capturePath(null,"start"),{title,extension}).catch(()=>null);
    if(sourceTracks.some(track=>track.readyState==="ended")){
      if(checkpoint)discardCheckpoint(checkpoint);
      throw new Error("La pestaña o el micrófono dejó de estar disponible.");
    }
    const session={recorder,stream,tracks,context,title,extension,blob:null,cancelled:false,saveOnStop:false,reason:"",
      id:checkpoint?.id,chunks,sent:0,flushing:null};
    let bytes=0, timeout, levelsTimer;
    recording=session;
    const interrupt=(message)=>{
      session.reason=message;
      if(recorder.state!=="inactive")recorder.stop();
    };
    for(const track of sourceTracks){
      track.addEventListener("ended",()=>interrupt(tabMode&&sources[0].getTracks().includes(track)
        ?"Se dejó de compartir la pestaña.":"El micrófono se desconectó."),{once:true});
    }
    recorder.ondataavailable=(event)=>{
      if(event.data.size&&!session.cancelled){chunks.push(event.data);bytes+=event.data.size;flushCapture(session);}
      if(bytes>=256*1024*1024)interrupt("Se alcanzó el límite de tamaño.");
    };
    recorder.onerror=()=>interrupt("El navegador interrumpió la grabación.");
    recorder.onstop=()=>{
      clearTimeout(timeout);
      clearInterval(levelsTimer);
      releaseRecording(tracks,context);
      if(session.cancelled||recording!==session)return;
      $("record-pause").hidden=true;
      $("record-levels").hidden=true;
      if(!chunks.length){
        discardCheckpoint(session);
        resetRecording();$("record-status").textContent="No se recuperó audio.";return;
      }
      session.blob=new Blob(chunks,{type});
      $("record-stop").textContent="Guardar audio capturado";
      $("record-stop").disabled=false;
      $("record-status").textContent=(session.reason||"Captura apagada.")+" Puedes guardar o descartar el audio capturado.";
      if(session.saveOnStop)storeRecording();
    };
    recorder.start(1000);
    $("record-checkpoint").hidden=false;
    $("record-checkpoint").textContent=session.id?"Preparando recuperación en Windows…"
      :"El respaldo no está disponible. Mantén abierta esta pestaña hasta guardar.";
    timeout=setTimeout(()=>interrupt("Se alcanzó el límite de dos horas."),2*60*60*1000);
    if(analysers.length){
      $("tab-level").value=0;
      $("mic-level").value=0;
      $("mic-level-row").hidden=!withMic;
      $("record-levels").hidden=false;
      const samples=new Float32Array(analysers[0].fftSize);
      levelsTimer=setInterval(()=>{
        const meters=[$("tab-level"),$("mic-level")];
        for(const [index,analyser] of analysers.entries()){
          analyser.getFloatTimeDomainData(samples);
          const peak=Math.max(Math.max(...samples),-Math.min(...samples));
          meters[index].value=recorder.state==="recording"?Math.min(100,peak*100):0;
        }
      },180);
    }
    $("record-status").textContent="● GRABANDO";
    $("record-start").hidden=true;
    $("record-close").disabled=false;
    $("record-close").textContent="Descartar";
    $("record-pause").textContent="Pausar";
    $("record-pause").hidden=false;
    $("record-stop").disabled=false;
    $("record-stop").hidden=false;
  }catch(error){
    releaseRecording([...sources.flatMap(source=>source.getTracks()),...(stream?.getTracks()||[])],context);
    resetRecording();
    $("record-status").textContent=error.name==="NotAllowedError"?"El navegador no concedió permiso para la captura.":error.message;
  }
};
$("record-pause").onclick=()=>{
  if(!recording)return;
  const {recorder,tracks}=recording;
  if(recorder.state==="inactive")return;
  const pause=recorder.state==="recording";
  for(const track of tracks)if(track.kind==="audio")track.enabled=!pause;
  if(pause)recorder.pause();else recorder.resume();
  $("record-pause").textContent=pause?"Reanudar":"Pausar";
  $("record-status").textContent=pause?"Grabación en pausa. Reanuda o detén la captura.":"● GRABANDO";
};
async function storeRecording(){
  const session=recording, {blob,title,extension}=session;
  $("record-stop").disabled=true;$("record-close").disabled=true;
  $("record-status").textContent="Guardando en esta PC…";
  try{
    if(session.id){
      if(!await flushCapture(session))throw new Error("Todavía queda audio por enviar a Windows.");
      selected=(await request(capturePath(session.id,"save"),{})).id;
      workState=null;
      resetRecording();$("record-dialog").close();showPage("meetings");
      await load();status("Grabación guardada en esta PC.");
    }else await saveMedia(blob,title,extension,()=>{
      resetRecording();$("record-dialog").close();showPage("meetings");
    });
  }catch(error){
    if(!recording){status(error.message,true);return;}
    $("record-status").textContent=error.message+" Puedes reintentar o descartar.";
    $("record-stop").disabled=false;$("record-close").disabled=false;
  }
}
$("record-stop").onclick=()=>{
  if(!recording)return;
  if(recording.blob){storeRecording();return;}
  if(recording.recorder.state==="inactive")return;
  recording.saveOnStop=true;
  recording.recorder.stop();
};

const today=new Date();
let calendarMonth=new Date(today.getFullYear(),today.getMonth(),1), calendarDay=null, calendarData=null;
const calendarKey=(value)=>[value.getFullYear(),String(value.getMonth()+1).padStart(2,"0"),String(value.getDate()).padStart(2,"0")].join("-");
const eventDay=(event)=>event.start.length===10?event.start:calendarKey(new Date(event.start));
const calendarDate=(key)=>new Date(key+"T00:00:00");

function unifiedEvents(result){
  const events=new Map();
  for(const [source,items] of [["Google",result.events],["Outlook",result.outlook.events]]){
    for(const [index,event] of items.entries()){
      const link=event.meet||event.teams;
      const time=event.start.length===10?event.start:Date.parse(event.start);
      const key=link?time+" "+link:source+":"+index;
      const saved=events.get(key);
      if(saved){
        saved.sources.add(source);
        for(const name of ["end","meet","teams"])if(!saved[name]&&event[name])saved[name]=event[name];
      }else{
        events.set(key,{...event,sources:new Set([source])});
      }
    }
  }
  return [...events.values()].sort((a,b)=>Date.parse(a.start)-Date.parse(b.start));
}

function providerKey(link, provider){
  try{
    const path=decodeURIComponent(new URL(link).pathname);
    if(provider==="meet")return path.match(/^\/([a-z]{3}-[a-z]{4}-[a-z]{3})$/i)?.[1].toLowerCase()||"";
    return path.match(/^\/(?:meet\/([A-Za-z0-9_-]{4,140})|l\/meetup-join\/(19:meeting_[A-Za-z0-9_@.:-]{8,230})\/0)\/?$/i)
      ?.slice(1).find(Boolean)?.toLowerCase()||"";
  }catch{return "";}
}

let operaPresence="";
async function showDetectedCalls(calls, signature){
  const banner=$("detected-calls");
  if(!calls.length){banner.hidden=true;banner.replaceChildren();return;}
  const calendar=await request("/api/calendar");
  if(signature!==operaPresence)return;
  const events=unifiedEvents(calendar), now=Date.now(), rows=[];
  for(const {provider,key} of calls){
    const name=provider==="meet"?"Google Meet":"Microsoft Teams";
    const candidates=events.filter(event=>{
      if(!key||!event[provider]||providerKey(event[provider],provider)!==key||event.start.length===10)return false;
      const start=Date.parse(event.start);
      return now>=start-30*60*1000&&now<=(Date.parse(event.end)||start+2*60*60*1000);
    });
    const title=candidates.length===1?candidates[0].title:name;
    const row=node("div",undefined,"row");
    row.append(node("p",candidates.length===1?"En llamada · "+title:"Llamada detectada en "+name),
      button("Preparar grabación",()=>openRecording(true,title)));
    rows.push(row);
  }
  banner.replaceChildren(...rows);
  banner.hidden=false;
}
window.addEventListener("message",(event)=>{
  if(event.source!==window||event.origin!==location.origin||!localSession)return;
  const message=event.data;
  if(message?.kind!=="meetingai-opera-presence"||!Array.isArray(message.calls))return;
  $("opera-state").textContent=message.enabled===true?"Detección local activa.":"Extensión instalada · detección pausada.";
  const unique=new Map();
  for(const call of (message.enabled===true?message.calls.slice(0,12):[])){
    if(!call||!["meet","teams"].includes(call.provider)||typeof call.key!=="string"||!/^[a-z0-9_@.:-]{0,240}$/.test(call.key))continue;
    unique.set(call.provider+":"+call.key,{provider:call.provider,key:call.key});
  }
  const signature=JSON.stringify([...unique.keys()].sort());
  if(signature===operaPresence)return;
  operaPresence=signature;
  showDetectedCalls([...unique.values()],signature).catch(()=>{if(operaPresence===signature)operaPresence="";});
});
$("opera-download").onclick=()=>run("Preparando descarga…",async()=>{
  const file=await request("/api/download/opera-extension",undefined,{blob:true});
  const href=URL.createObjectURL(file), link=node("a");
  link.href=href;link.download="MeetingAI-Opera.zip";link.click();
  setTimeout(()=>URL.revokeObjectURL(href),1000);
  status("Extensión lista para descomprimir.");
});

function updateScheduledLabels(){
  const now=Date.now();
  for(const label of $("calendar-items").querySelectorAll("[data-meeting-start]")){
    const start=Number(label.dataset.meetingStart), end=Number(label.dataset.meetingEnd);
    label.hidden=now<start-10*60*1000||now>end;
  }
}

function renderCalendar(){
  if(!calendarData)return;
  const events=unifiedEvents(calendarData), byDay={};
  for(const event of events){
    const key=eventDay(event);
    (byDay[key]??=[]).push(event);
  }
  const y=calendarMonth.getFullYear(), m=calendarMonth.getMonth(), prefix=calendarKey(calendarMonth).slice(0,7);
  const monthName=calendarMonth.toLocaleDateString("es",{month:"long",year:"numeric"});
  $("calendar-month").textContent=monthName;
  $("calendar-full-month").hidden=calendarDay===null;
  $("calendar-agenda-title").textContent=calendarDay
    ? calendarDate(calendarDay).toLocaleDateString("es",{weekday:"long",day:"numeric",month:"long"})
    : "Agenda de "+monthName;
  const grid=$("calendar-grid");
  grid.replaceChildren(...["Lun","Mar","Mié","Jue","Vie","Sáb","Dom"].map(day=>node("span",day,"calendar-weekday")));
  const first=(calendarMonth.getDay()+6)%7;
  const total=new Date(y,m+1,0).getDate();
  const now=new Date(), current=calendarKey(now);
  for(let i=0;i<first;i++)grid.append(node("span","","calendar-gap"));
  for(let day=1;day<=total;day++){
    const dayDate=new Date(y,m,day), key=calendarKey(dayDate), count=byDay[key]?.length||0;
    const cell=button(String(day),()=>{calendarDay=key;renderCalendar();$("calendar-agenda-title").focus();});
    cell.className="calendar-day";
    cell.dataset.day=key;
    cell.setAttribute("aria-pressed",String(key===calendarDay));
    if(key===current)cell.setAttribute("aria-current","date");
    cell.setAttribute("aria-label",dayDate.toLocaleDateString("es",{dateStyle:"full"})+", "+count+(count===1?" cita":" citas"));
    if(count)cell.append(node("span",String(count),"calendar-count"));
    grid.append(cell);
  }
  const list=$("calendar-items");
  list.replaceChildren();
  const visible=calendarDay?(byDay[calendarDay]||[]):events.filter(event=>eventDay(event).startsWith(prefix));
  if(!visible.length)list.append(node("li","No hay citas para este periodo.","muted"));
  for(const event of visible){
    const row=node("li"), detail=event.start.length===10
      ? calendarDate(event.start).toLocaleDateString("es",{dateStyle:"medium"})+" · Todo el día"
      : date(event.start);
    row.append(node("strong",event.title),node("div",detail+" · "+[...event.sources].join(" y "),"muted"));
    const actions=node("div",undefined,"row");
    for(const [url,label] of [[event.meet,"Abrir Google Meet"],[event.teams,"Abrir Microsoft Teams"]]){
      if(!url)continue;
      const link=node("a",label);
      link.href=url;link.target="_blank";link.rel="noopener noreferrer";
      actions.append(link);
    }
    if(event.meet||event.teams){
      if(event.start.length>10){
        const start=Date.parse(event.start);
        const badge=node("span","En horario de reunión","calendar-upcoming");
        badge.dataset.meetingStart=start;
        badge.dataset.meetingEnd=Date.parse(event.end)||start+60*60*1000;
        actions.append(badge);
      }
      actions.append(button("Preparar grabación",()=>openRecording(true,event.title)));
    }
    if(event.meet&&calendarData.meet_enabled)actions.append(button("Importar transcripción",()=>openMeet(event.meet,event.title)));
    if(actions.childElementCount)row.append(actions);
    list.append(row);
  }
  updateScheduledLabels();
}
$("calendar-agenda-title").tabIndex=-1;
for(const [id,change] of [["calendar-previous",-1],["calendar-next",1]]){
  $(id).onclick=()=>{
    calendarMonth=new Date(calendarMonth.getFullYear(),calendarMonth.getMonth()+change,1);
    calendarDay=null;renderCalendar();
  };
}
$("calendar-today").onclick=()=>{
  const now=new Date();
  calendarMonth=new Date(now.getFullYear(),now.getMonth(),1);
  calendarDay=calendarKey(now);renderCalendar();
};
$("calendar-full-month").onclick=()=>{calendarDay=null;renderCalendar();};

async function calendar() {
  const result=await request("/api/calendar");
  calendarData=result;
  const imported=result.mode==="file";
  const local=localSession?.local===true, outlook=result.outlook;
  $("calendar-unlink").hidden=!result.connected;
  $("calendar-unlink").textContent=imported?"Quitar calendario importado":"Desconectar";
  $("calendar-sync").disabled=!result.connected||imported;
  $("calendar-link").hidden=localSession?.local===false;
  $("calendar-ical-link").hidden=localSession?.local===false;
  $("calendar-file-button").hidden=localSession?.local===false||(result.connected&&!imported);
  $("meet-import").hidden=!result.meet_enabled;
  $("calendar-state").textContent=imported
    ? "Calendario importado · Para actualizarlo, carga un archivo nuevo."
    : result.connected
    ? (result.mode==="ical"?"Google Calendar conectado por iCal":"Conectado a Google Calendar")+" · "+(result.last_sync?date(result.last_sync):"pendiente de sincronizar")
    : (localSession?.local===false ? "Conecta el calendario una vez desde MeetingAI en Windows. Aquí se verán los eventos." : "Usa el enlace privado iCal para ver tus citas y abrir sus enlaces de Google Meet.");
  if(result.last_error) $("calendar-state").textContent += " · "+result.last_error;
  $("outlook-link").hidden=!local;
  $("outlook-file-button").hidden=!local||outlook.mode==="oauth";
  $("outlook-sync").hidden=outlook.mode!=="oauth";
  $("outlook-unlink").hidden=!outlook.mode;
  $("outlook-state").textContent=outlook.mode==="file"?"Copia local de Outlook · "+date(outlook.last_sync)
    : outlook.mode==="oauth"?"Outlook sincronizado · "+date(outlook.last_sync)
    : "Outlook aún no está conectado.";
  if(outlook.last_error)$("outlook-state").textContent+=" · "+outlook.last_error;
  renderCalendar();
}
$("outlook-link").onclick=()=>{
  if(busy)return;
  $("outlook-callback").textContent="http://localhost:"+location.port+"/oauth/microsoft/callback";
  $("outlook-error").textContent="";
  $("outlook-dialog").showModal();
};
$("outlook-form").onsubmit=async(event)=>{
  event.preventDefault();
  if(busy)return;
  busy=true;
  const feedback=$("outlook-error");
  feedback.textContent="Preparando inicio de sesión…";
  try{
    const form=new FormData(event.currentTarget);
    const {url}=await request("/api/calendar/outlook/connect",{
      client_id:form.get("client_id").trim(),tenant_id:form.get("tenant_id").trim()
    });
    $("outlook-dialog").close();
    location.assign(url);
  }catch(error){feedback.textContent=error.message;}
  finally{busy=false;}
};
$("outlook-sync").onclick=()=>run("Sincronizando Outlook…",async()=>{
  await request("/api/calendar/outlook/sync",{});
  await calendar();status("Outlook actualizado.");
});
$("outlook-unlink").onclick=()=>run("",async()=>{
  if(!confirm("¿Quitar la copia local del calendario de Outlook?"))return;
  await request("/api/calendar/outlook/disconnect",{});
  await calendar();status("Outlook retirado de MeetingAI.");
});
$("outlook-file-button").onclick=()=>{if(!busy)$("outlook-file").click();};
$("outlook-file").onchange=()=>{
  const input=$("outlook-file"), file=input.files[0];
  input.value="";
  if(file)run("Importando Outlook en esta PC…",async()=>{
    const {count}=await request("/api/calendar/outlook/import-file",file,{raw:true});
    await calendar();status("Outlook importado. Citas encontradas: "+count+".");
  });
};
$("calendar-file-button").onclick=()=>{if(!busy)$("calendar-file").click();};
$("calendar-file").onchange=()=>{
  const input=$("calendar-file"), file=input.files[0];
  input.value="";
  if(file)run("Importando calendario en esta PC…",async()=>{
    const {count}=await request("/api/calendar/import-file",file,{raw:true});
    await calendar();status("Calendario importado. Citas encontradas: "+count+".");
  });
};
$("calendar-ical-link").onclick=()=>{
  if(busy)return;
  $("ical-form").reset();$("ical-error").textContent="";$("ical-dialog").showModal();
};
$("ical-dialog").addEventListener("close",()=>$("ical-form").reset());
$("ical-form").onsubmit=async(event)=>{
  event.preventDefault();
  if(busy)return;
  const field=event.currentTarget.elements.url, feedback=$("ical-error");
  busy=true;$("ical-submit").disabled=true;feedback.textContent="Consultando tu calendario en Google…";
  try{
    const {count}=await request("/api/calendar/connect-ical",{url:field.value.trim()});
    $("ical-dialog").close();await calendar();status("Sincronización completada. Eventos encontrados: "+count+".");
  }catch(error){feedback.textContent=error.message;}
  finally{busy=false;$("ical-submit").disabled=false;}
};
$("calendar-link").onclick=()=>{
  if(!busy){$("calendar-connect-error").textContent="";$("calendar-dialog").showModal();}
};
$("calendar-form").onsubmit=async(event)=>{
  event.preventDefault();
  if(busy)return;
  const form=new FormData(event.currentTarget), file=form.get("credentials");
  const feedback=$("calendar-connect-error");
  if(file.size>16000){feedback.textContent="El archivo debe pesar menos de 16 KB.";return;}
  busy=true;feedback.textContent="Preparando la autorización de Google…";
  try {
    const config=JSON.parse(await file.text());
    if(!config.installed)throw new Error("Selecciona el JSON de un cliente de escritorio, no de una aplicación web.");
    const result=await request("/api/calendar/connect",{...config,meet:form.has("meet")});
    $("calendar-form").reset();$("calendar-dialog").close();location.assign(result.url);
  } catch(error) {
    feedback.textContent=error instanceof SyntaxError?"El archivo seleccionado no contiene JSON válido.":error.message;
  } finally {busy=false;}
};
$("calendar-sync").onclick=()=>run("Sincronizando calendario…",async()=>{await request("/api/calendar/sync",{});await calendar();status("Calendario actualizado.");});
$("calendar-unlink").onclick=()=>run("",async()=>{
  if(!confirm("¿Quitar el calendario de MeetingAI y borrar su copia local?"))return;
  await request("/api/calendar/disconnect",{});await calendar();status("Calendario retirado de MeetingAI.");
});
function openMeet(url="", title="") {
  if(busy || (changed() && !confirm("¿Descartar los cambios sin guardar?"))) return;
  const form=$("meet-form");
  form.elements.url.value=url; form.elements.title.value=title;
  $("meet-dialog").showModal();
}
$("meet-import").onclick=()=>openMeet();
$("meet-form").onsubmit=(event)=>{
  event.preventDefault();
  const values=Object.fromEntries(new FormData(event.currentTarget));
  $("meet-dialog").close();
  run("Importando la transcripción de Google Meet…",async()=>{
    selected=(await request("/api/calendar/import-meet",values)).id;
    showPage("meetings");await load();status("Transcripción de Meet guardada en esta PC.");
  });
};
$("pair-device").onclick=()=>run("",async()=>{
  const {code,url}=await request("/api/access/code",{});
  $("pair-code").textContent=code;
  $("pair-url").href=url;$("pair-url").textContent=url;
  $("pair-dialog").showModal();
});

$("access-form").onsubmit=(event)=>{
  event.preventDefault();
  const code=new FormData(event.currentTarget).get("code");
  run("Conectando este equipo…",async()=>{
    await request("/api/access/claim",{code});
    event.target.reset();
    await startSession();
    status("Este equipo ya tiene acceso.");
  });
};
async function startSession() {
  if(fragment) {
    try { await request("/api/access/claim",{key:fragment}); } catch {}
  }
  try { localSession=await request("/api/session"); }
  catch {
    const access=await request("/api/access");
    $("meetings").hidden=true;$("calendar").hidden=true;$("meeting-actions").hidden=true;
    document.body.classList.add("locked");
    $("access-panel").hidden=false;$("access-form").hidden=!access.remote;
    $("access-help").textContent=access.remote
      ? "En Windows, abre MeetingAI y elige Conectar una Mac u otro equipo para obtener un código."
      : "Abre MeetingAI con Abrir_MeetingAI_Web.cmd en la PC de Windows para iniciar sesión.";
    return;
  }
  $("access-panel").hidden=true;
  document.body.classList.remove("locked");
  $("pair-device").hidden=!(localSession.local&&localSession.remote_url);
  showPage("meetings");
  const query=new URLSearchParams(location.search);
  if(query.has("calendar")||query.has("outlook")){
    showPage("calendar");await calendar();
    const provider=query.has("outlook")?"Outlook":"Google";
    $("calendar-sources").open=true;
    status(query.get(query.has("outlook")?"outlook":"calendar")==="connected"
      ?provider+" autorizado. La sincronización queda activa mientras MeetingAI esté abierto."
      :"La autorización de "+provider+" no se completó.");
    history.replaceState(null,"",location.pathname);
  }
  await refresh();
}
run("",startSession);
setInterval(()=>{if(localSession&&selected) updateWork().catch(()=>{});},3000);
setInterval(()=>{if(!$("calendar").hidden)updateScheduledLabels();},60000);
