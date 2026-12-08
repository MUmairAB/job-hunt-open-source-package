/** Exercise local UI interactions in an isolated DOM stand-in; no microphone or sockets. */
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

class Node {
  constructor(tag = "div") {
    this.tag = tag; this.children = []; this.dataset = {}; this.events = {};
    this.textContent = ""; this.value = ""; this.disabled = false; this.hidden = false;
    this.classList = {toggle() {}}; this.style = {setProperty() {}};
  }
  append(...nodes) { this.children.push(...nodes); }
  prepend(node) { this.children.unshift(node); }
  replaceChildren(...nodes) { this.children = nodes; }
  addEventListener(name, callback) { this.events[name] = callback; }
  setAttribute() {}
  focus() {}
  get innerHTML() { throw new Error("Untrusted HTML rendering is forbidden"); }
  set innerHTML(value) { throw new Error("Untrusted HTML rendering is forbidden"); }
}
const ids = [...fs.readFileSync("src/jobcopilot/ui/assets/index.html", "utf8").matchAll(/id="([^"]+)"/g)].map(match => match[1]);
const nodes = Object.fromEntries(ids.map(id => [id, new Node()]));
for (const id of ["jobs", "profile", "tracker", "assistant", "drafts", "digest"]) nodes[id].id = id;
const nav = ["jobs", "profile", "tracker", "assistant", "drafts", "digest"].map(view => {const node = new Node("button"); node.dataset.view = view; return node;});
const requests = []; let permissionRequests = 0, tracksStopped = 0, processor, playbackStopped = 0;
const malicious = '<img src=x onerror="alert(1)">';
const responses = {
  session: {configured_mode:"auto",voice:{enabled:true,transcription_configured:true,synthesis_configured:true,max_recording_seconds:30}},
  jobs: [{id:1,title:malicious,company:"Synthetic Company",location:"Remote"}],
  "jobs/1": {id:1,title:malicious,url:"javascript:alert(1)",description_text:malicious,fit:{evidence:["EV-001"]}},
  "jobs/1/application": {
    job_id:1,title:"Synthetic role",company:"Synthetic Company",posting_status:"open",source_url:"javascript:alert(1)",
    mode:"manual",owner_review_required:true,missing_documents:["cover_letter"],
    documents:[
      {kind:"cv_bullet",text:"Synthetic project.\nBuilt a Python model.",evidence_ids:["EV-001","EV-002"],question:"",answer_bank_ids:[]},
      {kind:"short_answer",text:malicious,evidence_ids:[],question:"Synthetic approved question?",answer_bank_ids:["AB-001"]},
    ],
    checklist:["Review the original posting.","Review each answer."],
  },
  evidence: [{id:"EV-001",text:malicious}],
  "job-facets": {total:3,matching:1,passing:1,employers:[{name:"Synthetic Company",count:2},{name:malicious,count:1}],work_types:{remote:1,hybrid:0,onsite:1,unknown:1}},
  "jobs/2": {id:2,title:"Synthetic labelled role",company:"Synthetic Company",description_text:"Synthetic",
    match:{score:0.8,passed_filters:true,components:{coverage:0.8,role:1},filters:[],red_flags:[],missing:[],
      matched:[{skill:"Python",level:"must",evidence_ids:["EV-001","EV-002","EV-003"],via:null}]},
    evidence:{"EV-001":{source:"cv",label:"CV · Skills",text:"Synthetic statement one."},"EV-002":{source:"cv",label:"CV · Skills",text:"Synthetic statement two."},"EV-003":{source:"github",label:malicious,text:"Synthetic statement three."}}},
  tracker:{applications:[],reminders:[],unresolved:[]},drafts:[],digest:{text:"Synthetic digest"},
  "voice/transcribe":{text:"Unedited transcript"},
  ask:{status:"answered",run_id:"run-1",text:malicious,value:malicious,references:[{evidence_id:"EV-001",text:malicious}]},
};
function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}
let closeDeferred = null;
let permissionDeferred = null;
class FakeAudioContext {
  constructor() {this.sampleRate=48000; this.destination={}; this.state="running";}
  async resume() {}
  async close() {const pending=closeDeferred;if(pending)await pending.promise;this.state="closed";}
  createMediaStreamSource() {return {connect(){},disconnect(){}};}
  createScriptProcessor() {processor={connect(){},disconnect(){},onaudioprocess:null}; return processor;}
  createGain() {return {gain:{value:1},connect(){},disconnect(){}};}
}
class FakeAudio {
  async play() {}
  pause() {playbackStopped++;}
  removeAttribute() {}
  load() {}
}
let permissionDenied = false;
const sandbox = {
  document:{getElementById:id=>nodes[id],createElement:tag=>new Node(tag),querySelector:()=>({content:"synthetic-token"}),querySelectorAll:selector=>selector===".view"?Object.values(nodes).filter(node=>node.id):nav},
  navigator:{mediaDevices:{getUserMedia:async options=>{permissionRequests++;assert.deepEqual(JSON.parse(JSON.stringify(options)),{audio:true,video:false});if(permissionDenied)throw new Error("denied");if(permissionDeferred)return permissionDeferred.promise;return {getTracks:()=>[{stop(){tracksStopped++;}}]};}}},
  AudioContext:FakeAudioContext,Audio:FakeAudio,
  URL:class extends URL {static createObjectURL(){return "blob:synthetic";} static revokeObjectURL(){}},
  AbortController,Float32Array,ArrayBuffer,DataView,Map,Number,JSON,String,Math,setTimeout,clearTimeout,
  fetch:async (url,options)=>{requests.push({url,options});assert.equal(options.headers["X-JHC-Session"],"synthetic-token");const route=url.slice(5).split("?")[0];return {ok:responses[route]!==null,json:async()=>responses[route],blob:async()=>new Blob(["synthetic audio"])};},
};
sandbox.window={AudioContext:FakeAudioContext,addEventListener(){},prompt:()=>"Synthetic question"};
vm.runInNewContext(fs.readFileSync("src/jobcopilot/ui/assets/app.js","utf8"),sandbox);
const settle=()=>new Promise(resolve=>setTimeout(resolve,10));
const click=async node=>{assert.equal(node.disabled,false);await node.events.click();await settle();};
const all=node=>[node,...node.children.flatMap(all)];
const staleDraft=all(sandbox.renderDraft({id:1,kind:"cv_bullet",status:"ready_for_review",stale_source:true,sentences:[{text:"Historical synthetic fact.",support_status:"exact_evidence"}]})).map(node=>node.textContent).join(" | ");
assert.match(staleDraft,/Historical draft · sources changed/);
assert.match(staleDraft,/Prepare a new draft/);
assert.doesNotMatch(staleDraft,/Evidence checked|ready_for_review/);
const freshDraft=all(sandbox.renderDraft({text:"Complete synthetic fact.",sentences:[{text:"Complete synthetic fact.",support_status:"exact_evidence"}]}));
assert.equal(freshDraft.filter(node=>node.textContent==="Complete synthetic fact.").length,1);
await settle();
assert.equal(permissionRequests,0,"Page load must never request microphone access");
assert.equal(nodes["job-list"].children[0].children[0].textContent,malicious);
await click(nodes["job-list"].children[0].children.at(-1));
assert.equal(all(nodes["job-detail"]).filter(node=>node.tag==="a").length,0,"Reject executable source URL");
assert.ok(all(nodes["job-detail"]).some(node=>node.textContent===malicious));
assert.equal(requests.some(request=>request.url.endsWith("/application")),false,"Prepare only on click");
const preparePacket=all(nodes["job-detail"]).find(node=>node.tag==="button"&&node.textContent==="Prepare Manual packet");
assert.ok(preparePacket);
const manualPacketText=()=>all(nodes["job-detail"]).map(node=>node.textContent).join(" | ");
await click(preparePacket);
const packetRequest=requests.find(request=>request.url==="/api/jobs/1/application");
assert.ok(packetRequest);
assert.equal(packetRequest.options.method||"GET","GET");
assert.equal(requests.some(request=>request.url==="/api/draft"),false);
assert.match(manualPacketText(),/Owner review required/i);
for(const value of ["Synthetic role","Synthetic Company","open","Synthetic project.","EV-001","EV-002","Synthetic approved question?","AB-001",malicious,"Cover letter","Review the original posting.","Review each answer."]){
  assert.ok(manualPacketText().includes(value),value);
}
assert.equal(all(nodes["job-detail"]).filter(node=>node.tag==="a").length,0,"Packet source must not become an unsafe link");
assert.equal(all(nodes["job-detail"]).some(node=>node.tag==="img"),false,"Prepared document must stay text");
assert.equal(all(nodes["job-detail"]).some(node=>node.tag==="button"&&/submit|approve|auto|assisted/i.test(node.textContent)),false);
responses["jobs/1/application"]=null;
await click(preparePacket);
assert.match(manualPacketText(),/could not prepare/i);
assert.doesNotMatch(manualPacketText(),/Synthetic approved question\?/);
responses["jobs/1/application"]={
  job_id:1,title:"Synthetic role",company:"Synthetic Company",posting_status:"open",
  mode:"manual",owner_review_required:true,documents:[],missing_documents:["cover_letter","cv_bullet"],checklist:[],
};
await click(preparePacket);
assert.match(manualPacketText(),/No current drafts/i);
assert.doesNotMatch(manualPacketText(),/Synthetic project|Synthetic approved question/);
permissionDenied=true;
await click(nodes.record);
assert.match(nodes["voice-status"].textContent,/permission denied/);
assert.equal(nodes.question.disabled,false);
assert.equal(requests.some(request=>request.url.includes("transcribe")),false);
permissionDenied=false;
await click(nodes.record);
assert.equal(permissionRequests,2);
assert.equal(nodes.record.disabled,true);
assert.equal(nodes["stop-record"].disabled,false);
processor.onaudioprocess({inputBuffer:{getChannelData:()=>new Float32Array(4800)}});
await click(nodes["stop-record"]);
assert.equal(tracksStopped,1);
assert.equal(nodes.question.value,"Unedited transcript");
assert.equal(requests.some(request=>request.url==="/api/ask"),false,"Transcription must await explicit Send");
const upload=requests.find(request=>request.url.includes("transcribe"));
assert.equal(upload.options.headers["Content-Type"],"audio/wav");
const wav=new DataView(upload.options.body);
assert.equal(wav.getUint32(24,true),16000);
assert.equal(wav.getUint16(22,true),1);
nodes.question.value="Edited synthetic question";
await nodes["ask-form"].events.submit({preventDefault(){}});
assert.equal(JSON.parse(requests.find(request=>request.url==="/api/ask").options.body).question,"Edited synthetic question");
assert.ok(all(nodes.conversation).some(node=>node.textContent===malicious));
assert.equal(all(nodes.conversation).filter(node=>node.textContent===malicious).length,1,"Render the answer value once");
const listen=all(nodes.conversation).find(node=>node.tag==="button"&&node.textContent==="Listen");
assert.ok(listen);
await click(listen);
assert.equal(nodes.record.disabled,true,"Microphone disabled during playback");
assert.deepEqual(JSON.parse(requests.find(request=>request.url.includes("synthesize")).options.body),{run_id:"run-1"});
await click(nodes["cancel-voice"]);
assert.equal(playbackStopped,1);
assert.equal(nodes.question.value,"");
await click(nodes.record);
processor.onaudioprocess({inputBuffer:{getChannelData:()=>new Float32Array(4800)}});
const uploadsBeforeCancel=requests.filter(request=>request.url.includes("transcribe")).length;
await click(nodes["cancel-voice"]);
assert.equal(tracksStopped,2);
assert.equal(requests.filter(request=>request.url.includes("transcribe")).length,uploadsBeforeCancel);
assert.equal(nodes.question.value,"");
// Cancelling while AudioContext.close is pending must prevent a later upload,
// and the old cleanup must leave a newer recording and its controls alone.
await click(nodes.record);
processor.onaudioprocess({inputBuffer:{getChannelData:()=>new Float32Array(4800)}});
const closing = deferred();
closeDeferred = closing;
const stopping = sandbox.stopRecord();
await settle();
const uploadsBeforeCleanupCancel=requests.filter(request=>request.url.includes("transcribe")).length;
await sandbox.cancelVoice();
assert.equal(nodes.record.disabled,false);
assert.equal(nodes["cancel-voice"].disabled,true);
assert.equal(nodes.question.value,"");
closeDeferred = null;
await click(nodes.record);
const newerProcessor = processor;
assert.equal(nodes["stop-record"].disabled,false);
closing.resolve();
await stopping;
await settle();
assert.equal(requests.filter(request=>request.url.includes("transcribe")).length,uploadsBeforeCleanupCancel);
assert.equal(nodes.record.disabled,true,"Stale cleanup must not enable Record during newer capture");
assert.equal(nodes["stop-record"].disabled,false,"Stale cleanup must preserve newer recording");
assert.equal(processor,newerProcessor);
assert.equal(nodes.question.value,"");
await sandbox.cancelVoice();
assert.equal(nodes.record.disabled,false,"Stale cleanup must not install a controller after cancel");

// A late microphone permission grant belongs to the cancelled request, even
// when another capture has started in the meantime.
const permission = deferred();
permissionDeferred = permission;
const tracksBeforePendingCancel = tracksStopped;
const pendingStart = sandbox.startRecord();
await settle();
assert.equal(nodes.record.disabled,true);
assert.equal(nodes["cancel-voice"].disabled,false);
await sandbox.cancelVoice();
permissionDeferred = null;
await click(nodes.record);
const currentProcessor = processor;
permission.resolve({getTracks:()=>[{stop(){tracksStopped++;}}]});
await pendingStart;
assert.equal(tracksStopped,tracksBeforePendingCancel+1,"Late permission stream must stop immediately");
assert.equal(processor,currentProcessor,"Late permission must not replace newer capture");
assert.equal(nodes["stop-record"].disabled,false);
assert.equal(requests.filter(request=>request.url.includes("transcribe")).length,uploadsBeforeCleanupCancel);
await sandbox.cancelVoice();
assert.equal(nodes.record.disabled,false);
assert.equal(nodes.question.value,"");
// A second cancellation can free the controls while the first cancellation's
// AudioContext.close is pending. Its eventual completion must stay stale.
await click(nodes.record);
const cancelClosing = deferred();
closeDeferred = cancelClosing;
const firstCancel = sandbox.cancelVoice();
await settle();
await sandbox.cancelVoice();
closeDeferred = null;
await click(nodes.record);
const newestStatus = nodes["voice-status"].textContent;
nodes.question.value="Newer capture review text";
cancelClosing.resolve();
await firstCancel;
assert.equal(nodes["voice-status"].textContent,newestStatus);
assert.equal(nodes.question.value,"Newer capture review text");
assert.equal(nodes["stop-record"].disabled,false);
await sandbox.cancelVoice();

// Filters travel to the server as query parameters and the bar shows the choices.
const jobRequests=()=>requests.filter(request=>request.url.startsWith("/api/jobs?"));
assert.ok(requests.some(request=>request.url.startsWith("/api/job-facets?")),"Load the filter summary with the list");
assert.ok(nodes["filter-employer"].children.some(node=>node.textContent==="Synthetic Company (2)"));
assert.ok(nodes["filter-employer"].children.some(node=>node.textContent===`${malicious} (1)`),"Employer names stay text");
assert.equal(nodes["clear-filters"].hidden,true);
nodes["filter-passes"].checked=true;
nodes["filter-employer"].value="Synthetic Company";
nodes["filter-work"].value="remote";
nodes["filter-fit"].value="70";
await nodes["filter-fit"].events.change();
await settle();
const filtered=jobRequests().at(-1).url;
for(const part of ["passes=true","employer=Synthetic%20Company","work_type=remote","min_fit=70","limit=100"])assert.ok(filtered.includes(part),part);
assert.equal(nodes["clear-filters"].hidden,false);
responses.jobs=[];
await nodes["filter-work"].events.change();
await settle();
const emptyText=all(nodes["job-list"]).map(node=>node.textContent).join(" | ");
assert.match(emptyText,/Passes my filters/);
assert.match(emptyText,/Employer: Synthetic Company/);
assert.match(emptyText,/Work type: Remote/);
await nodes["clear-filters"].events.click();
await settle();
assert.equal(nodes["filter-passes"].checked,false);
assert.equal(jobRequests().at(-1).url,"/api/jobs?query=&limit=100");

// Evidence appears by readable label, grouped, with IDs only as secondary detail.
await sandbox.loadJob(2);
await settle();
const detail=()=>all(nodes["job-detail"]);
assert.equal(detail().some(node=>/^EV-\d+$/.test(node.textContent)),false,"No bare evidence ID before opening a label");
const cvLabel=detail().find(node=>node.tag==="button"&&node.children.some(child=>child.textContent==="CV · Skills"));
assert.ok(cvLabel);
assert.ok(cvLabel.children.some(child=>child.textContent==="2 statements"));
assert.ok(detail().some(node=>node.textContent===malicious),"Labels stay text");
await click(cvLabel);
assert.ok(detail().some(node=>node.textContent==="Synthetic statement two."));
assert.ok(detail().some(node=>node.textContent==="EV-002"&&node.className==="ev-id"));
const labelledDraft=all(sandbox.renderDraft({id:3,kind:"cv_bullet",status:"ready_for_review",sentences:[{text:"Fact.",support_status:"exact_evidence",citations:[{evidence_id:"EV-001"}]}]},new Map([["EV-001",{label:"CV · Skills",source:"cv"}]])));
assert.ok(labelledDraft.some(node=>node.textContent==="CV · Skills"));
assert.equal(labelledDraft.some(node=>node.textContent==="EV-001"),false);
console.log("UI browser contract checks passed (synthetic DOM, no sockets or microphone).");
