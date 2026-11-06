'use strict';
const $ = s => document.querySelector(s);
let token = null, selected = 'L1', active = false, state = null, connected = false;
const controls = $('.louvers');
for (let i=1;i<=6;i++) {
  const b=document.createElement('button'); b.type='button'; b.dataset.louver=`L${i}`;
  b.innerHTML=`L${i}<span>OUTLET ${String(i).padStart(2,'0')}</span>`;
  b.setAttribute('aria-pressed',String(i===1));
  b.addEventListener('click',()=>{selected=b.dataset.louver; for(const x of controls.children)x.setAttribute('aria-pressed',String(x===b)); updateLimits();});
  controls.append(b);
}
function updateLimits(){
  const [min,max]=state?.limits[selected]??[0,75];
  for(const input of [$('#angle'),$('#range')]){input.min=min; input.max=max;}
  $('#min-label').textContent=`${min}° · minimum`; $('#max-label').textContent=`${max}° · limit`;
}
$('#range').addEventListener('input',()=>{$('#angle').value=$('#range').value;});
$('#angle').addEventListener('input',()=>{$('#range').value=$('#angle').value;});
async function post(path,body={}){
  const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Control-Token':token},body:JSON.stringify(body)});
  const data=await r.json(); if(!r.ok)throw new Error(data.error??'Request failed'); return data;
}
function feedback(message){$('#feedback').textContent=message;}
$('#apply').addEventListener('click',async()=>{
  const angle=Number($('#angle').value),[min,max]=state.limits[selected];
  if($('#angle').value.trim()===''||!Number.isFinite(angle)||angle<min||angle>max){feedback(`Enter an angle between ${min}° and ${max}°.`);return;}
  try{await post('/api/manual/target',{louver:selected,opening_deg:angle});active=true;feedback(`Target accepted: ${selected} → ${angle}°. ${state.dry_run?'Dry-run plan only.':'GPIO bench output enabled.'}`);}
  catch(e){active=false;feedback(e.message);}
});
async function stop(){active=false;try{await post('/api/manual/stop');feedback('Target released. Idle return is scheduled.');}catch(e){feedback(e.message);}}
$('#stop').addEventListener('click',stop);
$('#control-mode').addEventListener('change',async()=>{
  active=false;
  try{display(await post('/api/control/mode',{mode:$('#control-mode').value}));feedback('Control mode changed. Active batches finish before the latest goal.');}
  catch(e){feedback(e.message);$('#control-mode').value=state.control_mode;}
});

setInterval(async()=>{if(active&&!document.hidden&&connected){try{await post('/api/manual/heartbeat');}catch(e){active=false;feedback(e.message);}}},500);
document.addEventListener('visibilitychange',()=>{if(document.hidden&&active)stop();});
window.addEventListener('pagehide',()=>{if(active&&token)fetch('/api/manual/stop',{method:'POST',headers:{'Content-Type':'application/json','X-Control-Token':token},body:'{}',keepalive:true}).catch(()=>{});});
function display(s){
  state=s; connected=!s.error;
  $('#mode-label').textContent=s.dry_run?'DRY RUN':'GPIO BENCH LIVE';
  $('#output-label').textContent=s.dry_run?'Motor output disabled':'Physical output enabled';
  $('#calibration-label').textContent=s.dry_run?'Dry-run / verify calibration':'Bench servo output active';
  $('#output-notice').textContent=s.dry_run?'Angles are louver openings, not servo shaft angles. No GPIO or I²C writes.':'GPIO pulses are enabled for one calibrated detached servo. No physical position feedback.';
  $('#adapter-title').textContent=s.output_backend==='gpio'?'GPIO / LGPIO ADAPTER':'PCA9685 ADAPTER';
  for(const button of controls.children)button.disabled=!s.available_louvers.includes(button.dataset.louver);
  if(!s.available_louvers.includes(selected)){selected=s.available_louvers[0];for(const button of controls.children)button.setAttribute('aria-pressed',String(button.dataset.louver===selected));}
  $('#connection').textContent=s.error?'Controller error':'● Local controller online';
  const manual=s.control_mode==='manual';
  $('#apply').disabled=!connected||!manual;$('#stop').disabled=!connected||!manual;
  $('#control-mode').disabled=!connected||!s.vision;$('#control-mode').value=s.control_mode;
  for(const input of [$('#angle'),$('#range')])input.disabled=!manual;
  const vision=s.vision, decision=vision?.decision;
  if(vision){
    if(!$('#camera').getAttribute('src')){$('#camera').src='/stream.mjpg';$('#camera').hidden=false;$('#camera-placeholder').hidden=true;}
    $('#camera-status').textContent=`${vision.status.toUpperCase()}${vision.stale?' · STALE / AUTO IDLE':''}${vision.error?' · '+vision.error:''}`;
    $('#sector').textContent=decision?.selected_sector??'None';
    $('#observation').textContent=decision?`${decision.status} · ${decision.reason}`:'Awaiting first observation';
    $('#vision-rate').textContent=`${vision.processing_fps.toFixed(1)} FPS / ${vision.frame_age_s===null?'—':vision.frame_age_s.toFixed(2)+' s'}`;
  }
  const requested=s.requested_command?.louver_deg;
  $('#louver-plan').replaceChildren(...s.settled_estimate_deg.map((pose,i)=>{
    const name=`L${i+1}`,move=s.active_moves.find(m=>m.louver===name),goal=requested?.[i]??(s.target?.louver===name?s.target.opening_deg:s.limits[name][0]);
    const row=document.createElement('tr');
    for(const value of [name,`${goal}°`,move?`${move.opening_deg}°`:'—',pose===null?'Unknown':`${pose}°`,move?s.phase:pose===null?'Initializing':Math.abs(goal-pose)>=2?'Pending':'Settled estimate']){const cell=document.createElement('td');cell.textContent=value;row.append(cell);}
    return row;
  }));
  $('#phase').textContent=s.phase.replaceAll('_',' ').toUpperCase();
  $('#active').textContent=s.active_moves.length?s.active_moves.map(m=>`${m.louver} → ${m.opening_deg}°`).join(' · '):'No active move';
  $('#countdown').textContent=s.next_batch_in_s>0?`Next batch in ${s.next_batch_in_s.toFixed(2)} s · estimated timing`:'Ready for the latest target · estimate';
  $('#interval').textContent=`${s.batch_interval_s.toFixed(2)} s`;
  $('#lease').textContent=s.target?`${s.lease_remaining_s.toFixed(1)} s`:'Inactive';
  $('#requested').textContent=s.control_mode==='auto'?(s.requested_command?.target_louver??'Auto idle'):s.target?`${s.target.louver} / ${s.target.opening_deg}°`:'Idle';
  $('#pose').replaceChildren(...s.settled_estimate_deg.map((v,i)=>{const d=document.createElement('div');const label=document.createElement('small');label.textContent=`L${i+1}`;const value=document.createElement('strong');value.textContent=v===null?'—':`${v}°`;d.append(label,value);return d;}));
  $('#adapter-state').textContent=s.adapter?.status.replaceAll('_',' ')??'Waiting for a batch…';
  $('#pulse').textContent=s.adapter?.operations.map(o=>`${o.louver}: ${o.bcm_pin!==undefined?`BCM${o.bcm_pin}`:o.pca_channel===null?'channel pending':`CH${o.pca_channel}`} / ${o.pulse_us===null?'calibration needed':`${o.pulse_us.toFixed(1)} µs`}`).join(' · ')||'No mapped output in this batch';
  $('#json').textContent=JSON.stringify({batch:s.last_batch,adapter:s.adapter},null,2);
  if(s.error)feedback(s.error);
  updateLimits();
}
async function poll(){
  try{if(!token){const r=await fetch('/api/session');if(!r.ok)throw new Error('Session unavailable');token=(await r.json()).token;}
    const r=await fetch('/api/state');if(!r.ok)throw new Error('Controller unavailable');display(await r.json());}
  catch(e){connected=false;active=false;$('#apply').disabled=true;$('#stop').disabled=true;$('#connection').textContent='Disconnected · target will expire';feedback(e.message);}
  setTimeout(poll,250);
}
poll();
