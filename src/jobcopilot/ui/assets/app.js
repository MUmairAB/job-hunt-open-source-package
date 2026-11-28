"use strict";
const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="jhc-session"]').content;
const titles = {
  jobs:["Your next opportunity","Explore jobs and the evidence behind your fit."],profile:["A profile you can stand behind","Every statement starts with evidence."],tracker:["Make room for your next step","Review application history and follow-ups."],assistant:["A little clarity, on demand","Ask questions grounded in your local workspace."],drafts:["Make every claim count","Review prepared drafts and their sources."],digest:["Your search, in perspective","A concise view of your local job search."]
}
;
function el(tag,text,cls){
  const node=document.createElement(tag);
  if(text!==undefined)node.textContent=String(text);
  if(cls)node.className=cls;
  return node;
}
function showError(error){
  $("notice").textContent=error.name==="AbortError"?"Cancelled. You can continue with text.":error.message;
}
async function api(path,options={
}
){
  const response=await fetch(`/api/${path}`,{
    ...options,cache:"no-store",headers:{
      "X-JHC-Session":token,...options.headers
    }
  }
  );
  if(!response.ok)throw new Error("This local operation could not be completed. Check configuration or try again.");
  return options.audio?response.blob():response.json();
}
function post(path,value,options={
}
){
  return api(path,{
    method:"POST",body:JSON.stringify(value),headers:{
      "Content-Type":"application/json"
    }
    ,...options
  }
  );
}
function jsonText(value){
  return typeof value==="string"?value:JSON.stringify(value,null,2);
}
function source(parent,url){
  try{
    const parsed=new URL(url);
    if(!["http:","https:"].includes(parsed.protocol)||parsed.username||parsed.password)return;
    const link=el("a","Open original source ↗");
    link.href=parsed.href;
    link.target="_blank";
    link.rel="noopener noreferrer";
    parent.append(link);
  }
  catch{
  }
}
function empty(parent,text){
  parent.replaceChildren(el("p",text));
}
function references(parent,refs){
  for(const ref of refs||[]){
    parent.append(el("div",jsonText(ref),"citation"));
  }
}
function card(title,subtitle){
  const node=el("article",undefined,"card");
  node.append(el("h3",title),el("p",subtitle));
  return node;
}
const documentLabels=new Map([
  ["cover_letter","Cover letter"],["cv_bullet","CV bullet"],
  ["why_company","Company answer"],["short_answer","Application answer"]
]);
let applicationReviewOutput;
let jobRequest=0;

function applicationList(parent,heading,items,headingLevel){
  if(!items.length)return;
  const list=el("ul");
  for(const item of items)list.append(el("li",item));
  parent.append(el(headingLevel,heading),list);
}
function renderApplicationPacket(packet){
  const content=el("div",undefined,"application-packet");
  content.append(el("h3",packet.title),el("p",`${packet.company} · Saved posting marked ${packet.posting_status}`));
  if(packet.source_url)content.append(el("p",packet.source_url,"posting-address"));
  content.append(el("p","Owner review required. Check the drafts before applying yourself.","review-required"));
  const documents=el("div",undefined,"stack");
  if(!packet.documents.length)documents.append(el("p","No current drafts are ready for review. Prepare drafts for this role, then prepare the packet again."));
  for(const document of packet.documents){
    const item=el("article",undefined,"application-document");
    item.append(el("h4",documentLabels.get(document.kind)||"Application draft"));
    if(document.question)item.append(el("p",document.question,"application-question long-text"));
    item.append(el("p",document.text,"application-copy long-text"));
    applicationList(item,"Evidence references",document.evidence_ids,"h5");
    applicationList(item,"Answer bank references",document.answer_bank_ids,"h5");
    documents.append(item);
  }
  content.append(documents);
  applicationList(content,"Missing documents",packet.missing_documents.map(kind=>documentLabels.get(kind)||kind),"h4");
  applicationList(content,"Review checklist",packet.checklist,"h4");
  return content;
}
function applicationReview(jobId){
  const section=el("section",undefined,"application-review");
  section.setAttribute("aria-label","Manual application review");
  const button=el("button","Prepare Manual packet");
  const output=el("div");
  applicationReviewOutput=output;
  button.addEventListener("click",async()=>{
    button.disabled=true;
    const view=el("div");
    const status=el("p","Preparing current drafts…");
    status.setAttribute("role","status");
    view.append(status);
    output.replaceChildren(view);
    try{
      const packet=await api(`jobs/${jobId}/application`);
      view.append(renderApplicationPacket(packet));
      status.textContent="Manual packet ready for review.";
      status.className="sr";
    }
    catch{
      status.textContent="Could not prepare the Manual packet. Check the saved posting and try again.";
    }
    finally{
      button.disabled=false;
    }
  });
  section.append(button,output);
  return section;
}
async function loadJobs(event){
  event?.preventDefault();
  const jobs=await api(`jobs?query=${encodeURIComponent($("search").value)}&limit=50`);
  const list=$("job-list");
  list.replaceChildren();
  if(!jobs.length)empty(list,"No saved jobs match this search.");
  for(const job of jobs){
    const node=card(job.title,`${job.company||job.company_name||""} · ${job.location||"Location unspecified"}`);
    node.append(el("span",job.remote_type||job.status||"Saved role","tag"));
    const button=el("button","Explore role","secondary");
    button.addEventListener("click",()=>loadJob(job.id).catch(showError));
    node.append(button);
    list.append(node);
  }
}
async function loadJob(id){
  const panel=$("job-detail");
  const request=++jobRequest;
  applicationReviewOutput=undefined;
  empty(panel,"Loading role…");
  const job=await api(`jobs/${id}`);
  if(request!==jobRequest)return;
  const postingDetails=[job.company||job.company_name,job.location].filter(Boolean).join(" · ");
  panel.replaceChildren(el("p","ROLE DETAILS","eyebrow"),el("h2",job.title),el("p",postingDetails));
  source(panel,job.url_canonical||job.url);
  panel.append(applicationReview(id));
  panel.append(el("h3","Evidence-backed fit"),el("pre",jsonText(job.fit||job.match||job.explanation||"Fit has not been computed for this role.")),el("h3","Job description"),el("p",job.description_text||job.description||"No description available.","long-text"));
  const actions=el("div",undefined,"actions");
  for(const [kind,label] of [["cover_letter","Prepare cover letter"],["cv_bullet","Prepare CV bullet"],["why_company","Prepare company answer"],["short_answer","Prepare answer"]]){
    const button=el("button",label,"secondary");
    button.addEventListener("click",async()=>{
      button.disabled=true;
      try{
        const question=kind==="short_answer"?window.prompt("Enter the application question. Legal and attestation answers require approved entries."):"";
        if(question===null)return;
        const result=await post("draft",{
          job_id:id,kind,question
        }
        );
        await navigate("drafts");
        if(!result.id||!Array.from($("draft-list").children).some(node=>node.dataset.draftId===String(result.id)))$("draft-list").prepend(renderDraft(result));
      }
      catch(error){
        showError(error);
      }
      finally{
        button.disabled=false;
      }
    }
    );
    actions.append(button);
  }
  panel.append(actions);
}
async function loadEvidence(){
  const list=$("evidence-list");
  list.replaceChildren();
  const items=await api("evidence");
  if(!items.length)empty(list,"No evidence imported yet. Use the local profile import commands to begin.");
  for(const item of items){
    const node=card(item.id,item.source||item.source_type||"Evidence");
    node.append(el("span",item.review_status||"Review required","tag"));
    if(item.context)node.append(el("p",item.context,"long-text"));
    node.append(el("p",item.text,"long-text"));
    source(node,item.url);
    list.append(node);
  }
}
async function loadTracker(){
  const data=await api("tracker");
  const parent=$("tracker-content");
  parent.replaceChildren();
  const board=el("div",undefined,"board");
  const groups=new Map();
  for(const item of data.applications||[]){
    const status=item.status||"Unknown";
    if(!groups.has(status))groups.set(status,[]);
    groups.get(status).push(item);
  }
  for(const [status,items]of groups){
    const column=el("section");
    column.append(el("h3",`${status} · ${items.length}`));
    for(const item of items){
      const node=card(item.title||item.job_title||`Application ${item.id}`,item.company||item.company_name||"");
      node.append(el("pre",jsonText(item)));
      column.append(node);
    }
    board.append(column);
  }
  parent.append(board);
  if(!groups.size)parent.append(el("p","No application history imported yet."));
  for(const [key,title]of [["reminders","Follow-up reminders"],["unresolved","Unresolved messages"]]){
    parent.append(el("h2",title));
    const rows=data[key]||[];
    if(!rows.length)parent.append(el("p","None to review."));
    for(const row of rows)parent.append(el("pre",jsonText(row),"panel"));
  }
}
function renderDraft(draft){
  const stale=draft.stale_source===true;
  const node=card(`${draft.kind||"Prepared draft"} · ${stale?"Historical draft · sources changed":draft.status||"Review required"}`,draft.id?`Draft ${draft.id}`:"Manual preparation only");
  if(draft.id)node.dataset.draftId=String(draft.id);
  if(stale)node.append(el("p","Sources or approvals have changed. Prepare a new draft and review its current evidence.","notice"));
  if(draft.text&&!draft.sentences?.length)node.append(el("p",draft.text,"long-text"));
  for(const sentence of draft.sentences||[]){
    node.append(el("p",sentence.text,"long-text"));
    node.append(el("span",stale?"Historical source snapshot":["exact_evidence","approved_answer"].includes(sentence.support_status)?"Evidence checked":sentence.support_status||"Review required","tag"));
    references(node,sentence.citations||sentence.references||sentence.evidence||sentence.evidence_ids);
  }
  references(node,draft.references||draft.citations);
  if(draft.error)node.append(el("p",draft.error));
  if(!draft.text&&!draft.sentences)node.append(el("pre",jsonText(draft)));
  return node;
}
async function loadDrafts(){
  const drafts=await api("drafts");
  const parent=$("draft-list");
  parent.replaceChildren();
  if(!drafts.length)empty(parent,"Select a saved job to prepare a draft.");
  for(const draft of drafts)parent.append(renderDraft(draft));
}
async function navigate(view){
  if(view!=="jobs")applicationReviewOutput?.replaceChildren();
  document.querySelectorAll(".view").forEach(node=>node.hidden=node.id!==view);
  document.querySelectorAll("nav button").forEach(node=>{
    node.classList.toggle("active",node.dataset.view===view);
    node.setAttribute("aria-current",node.dataset.view===view?"page":"false");
  }
  );
  $("page-title").textContent=titles[view][0];
  $("subtitle").textContent=titles[view][1];
  $("notice").textContent="";
  if(view==="jobs")await loadJobs();
  if(view==="profile")await loadEvidence();
  if(view==="tracker")await loadTracker();
  if(view==="drafts")await loadDrafts();
  if(view==="digest")$("digest-text").textContent=(await api("digest")).text;
}
let speechInput=false,speechOutput=false,maxDuration=30,recording=null,voiceController=null,playback=null,playbackURL=null,capturePending=false,voiceEpoch=0;
function voiceStatus(text){
  $("voice-status").textContent=text;
}
function updateVoice(){
  const active=!!recording||capturePending;
  $("record").disabled=!speechInput||active||!!playback||!!voiceController;
  $("stop-record").disabled=!recording;
  $("cancel-voice").disabled=!active&&!voiceController&&!playback;
}
async function releaseRecording(){
  const state=recording;
  recording=null;
  if(!state)return null;
  clearTimeout(state.timer);
  state.processor.onaudioprocess=null;
  state.source.disconnect();
  state.processor.disconnect();
  state.mute.disconnect();
  state.stream.getTracks().forEach(track=>track.stop());
  await state.context.close();
  updateVoice();
  return state;
}
function stopPlayback(){
  if(playback){
    playback.pause();
    playback.removeAttribute("src");
    playback.load();
    playback=null;
  }
  if(playbackURL){
    URL.revokeObjectURL(playbackURL);
    playbackURL=null;
  }
  updateVoice();
}
async function cancelVoice(){
  const epoch=++voiceEpoch;
  capturePending=false;
  voiceController?.abort();
  voiceController=null;
  const state=await releaseRecording();
  if(state)state.chunks.length=0;
  if(epoch!==voiceEpoch)return;
  stopPlayback();
  $("question").value="";
  voiceStatus("Voice cancelled. Audio and transcript cleared. You can type a question.");
  updateVoice();
}
function wav(state){
  const count=state.chunks.reduce((n,chunk)=>n+chunk.length,0);
  const input=new Float32Array(count);
  let at=0;
  for(const chunk of state.chunks){
    input.set(chunk,at);
    at+=chunk.length;
  }
  state.chunks.length=0;
  const length=Math.floor(input.length*16000/state.rate);
  const buffer=new ArrayBuffer(44+length*2);
  const view=new DataView(buffer);
  const write=(offset,text)=>{
    for(let i=0;
    i<text.length;
    i++)view.setUint8(offset+i,text.charCodeAt(i));
  }
  ;
  write(0,"RIFF");
  view.setUint32(4,36+length*2,true);
  write(8,"WAVEfmt ");
  view.setUint32(16,16,true);
  view.setUint16(20,1,true);
  view.setUint16(22,1,true);
  view.setUint32(24,16000,true);
  view.setUint32(28,32000,true);
  view.setUint16(32,2,true);
  view.setUint16(34,16,true);
  write(36,"data");
  view.setUint32(40,length*2,true);
  for(let i=0;
  i<length;
  i++){
    const start=Math.floor(i*state.rate/16000),end=Math.max(start+1,Math.floor((i+1)*state.rate/16000));
    let sample=0;
    for(let j=start;
    j<Math.min(end,input.length);
    j++)sample+=input[j];
    sample=Math.max(-1,Math.min(1,sample/(end-start)));
    view.setInt16(44+i*2,sample<0?sample*32768:sample*32767,true);
  }
  return buffer;
}
async function stopRecord(){
  const epoch=voiceEpoch;
  const state=await releaseRecording();
  if(!state)return;
  if(epoch!==voiceEpoch){
    state.chunks.length=0;
    return;
  }
  voiceController=new AbortController();
  updateVoice();
  voiceStatus("Transcribing locally. Review and edit the result before Send.");
  try{
    const result=await api("voice/transcribe",{
      method:"POST",headers:{
        "Content-Type":"audio/wav"
      }
      ,body:wav(state),signal:voiceController.signal
    }
    );
    if(epoch!==voiceEpoch)return;
    $("question").value=result.text||"";
    $("question").focus();
    voiceStatus("Transcript ready. Edit it, then select Send question.");
  }
  catch(error){
    if(epoch===voiceEpoch){
      showError(error);
      voiceStatus("Transcription unavailable. You can type your question.");
    }
  }
  finally{
    state.chunks.length=0;
    if(epoch===voiceEpoch){
      voiceController=null;
      updateVoice();
    }
  }
}
async function startRecord(){
  if(recording||playback||voiceController||capturePending)return;
  const epoch=++voiceEpoch;
  capturePending=true;
  updateVoice();
  voiceStatus(`Microphone requested. Recording is limited to ${maxDuration} seconds.`);
  let stream=null,context=null;
  try{
    stream=await navigator.mediaDevices.getUserMedia({
      audio:true,video:false
    }
    );
    if(epoch!==voiceEpoch){
      stream.getTracks().forEach(track=>track.stop());
      return;
    }
    context=new AudioContext();
    await context.resume();
    if(epoch!==voiceEpoch){
      stream.getTracks().forEach(track=>track.stop());
      await context.close();
      return;
    }
    const source=context.createMediaStreamSource(stream),processor=context.createScriptProcessor(4096,1,1),mute=context.createGain();
    mute.gain.value=0;
    recording={
      stream,context,source,processor,mute,chunks:[],rate:context.sampleRate,samples:0,timer:null
    }
    ;
    processor.onaudioprocess=event=>{
      if(!recording)return;
      const chunk=event.inputBuffer.getChannelData(0);
      const remain=Math.max(0,Math.floor(maxDuration*context.sampleRate)-recording.samples);
      if(remain>0){
        recording.chunks.push(new Float32Array(chunk.subarray(0,remain)));
        recording.samples+=Math.min(chunk.length,remain);
      }
      if(remain<=chunk.length)stopRecord().catch(showError);
    }
    ;
    source.connect(processor);
    processor.connect(mute);
    mute.connect(context.destination);
    recording.timer=setTimeout(()=>stopRecord().catch(showError),maxDuration*1000);
    voiceStatus(`Recording · maximum ${maxDuration} seconds. Stop to review your transcript.`);
  }
  catch{
    stream?.getTracks().forEach(track=>track.stop());
    if(context&&context.state!=="closed")await context.close();
    if(epoch===voiceEpoch)voiceStatus("Microphone unavailable or permission denied. Type your question instead.");
  }
  finally{
    if(epoch===voiceEpoch)capturePending=false;
    updateVoice();
  }
}
async function listen(runId){
  if(recording||capturePending)return;
  voiceController?.abort();
  voiceController=null;
  stopPlayback();
  const epoch=++voiceEpoch;
  voiceController=new AbortController();
  updateVoice();
  voiceStatus("Preparing speech locally…");
  try{
    const blob=await post("voice/synthesize",{
      run_id:runId
    }
    ,{
      audio:true,signal:voiceController.signal
    }
    );
    if(epoch!==voiceEpoch)return;
    playbackURL=URL.createObjectURL(blob);
    playback=new Audio(playbackURL);
    playback.onended=()=>{
      stopPlayback();
      voiceStatus("Playback finished.");
    }
    ;
    playback.onerror=()=>{
      stopPlayback();
      voiceStatus("Playback unavailable. Read the text answer.");
    }
    ;
    await playback.play();
    voiceStatus("Playing checked answer. Cancel voice stops playback.");
  }
  catch(error){
    if(epoch===voiceEpoch){
      stopPlayback();
      showError(error);
      voiceStatus("Speech unavailable. The text answer remains available.");
    }
  }
  finally{
    if(epoch===voiceEpoch){
      voiceController=null;
      updateVoice();
    }
  }
}
$("ask-form").addEventListener("submit",async event=>{
  event.preventDefault();
  const question=$("question").value.trim();
  if(!question||recording||capturePending)return;
  $("send").disabled=true;
  $("conversation").append(el("div",question,"message"));
  try{
    const answer=await post("ask",{
      question
    }
    );
    const node=el("article",undefined,"message");
    const value=answer.status==="answered"&&answer.value!==undefined&&answer.value!==null?answer.value:answer.text||answer.error||"No answer available.";
    node.append(el("strong",answer.status||"Answer"),el(typeof value==="object"?"pre":"p",jsonText(value),"long-text"));
    references(node,answer.references);
    if(speechOutput&&answer.run_id&&answer.status==="answered"){
      const button=el("button","Listen","secondary");
      button.addEventListener("click",()=>listen(answer.run_id));
      node.append(button);
    }
    $("conversation").append(node);
    $("question").value="";
  }
  catch(error){
    showError(error);
  }
  finally{
    $("send").disabled=false;
  }
}
);
$("search-form").addEventListener("submit",event=>loadJobs(event).catch(showError));
document.querySelectorAll("nav button").forEach(button=>button.addEventListener("click",()=>navigate(button.dataset.view).catch(showError)));
$("record").addEventListener("click",()=>startRecord().catch(showError));
$("stop-record").addEventListener("click",()=>stopRecord().catch(showError));
$("cancel-voice").addEventListener("click",()=>cancelVoice().catch(showError));
window.addEventListener("pagehide",()=>{
  voiceEpoch++;
  voiceController?.abort();
  if(recording){
    clearTimeout(recording.timer);
    recording.stream.getTracks().forEach(track=>track.stop());
    recording.chunks.length=0;
    recording.context.close();
    recording=null;
  }
  stopPlayback();
  $("question").value="";
}
);
(async()=>{
  try{
    const session=await api("session");
    const voice=session.voice||{
    }
    ;
    speechInput=!!voice.enabled&&!!voice.transcription_configured;
    speechOutput=!!voice.enabled&&!!voice.synthesis_configured;
    maxDuration=Math.min(60,Math.max(1,Number(voice.max_recording_seconds)||30));
    if(!navigator.mediaDevices?.getUserMedia||!window.AudioContext)speechInput=false;
    voiceStatus(speechInput?`Local transcription configured · maximum ${maxDuration} seconds. Select Record to request microphone access.`:"Voice input is not configured or available. Type your question below.");
    updateVoice();
    await loadJobs();
  }
  catch(error){
    showError(error);
  }
}
)();
