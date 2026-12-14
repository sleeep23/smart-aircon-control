'use strict';
let state=null, token='', busy=false, message='';
const $=id=>document.getElementById(id);
async function api(payload) {
 if(busy)return; busy=true;
 try {
  const response=await fetch('/api/calibrate',{method:'POST',headers:{'Content-Type':'application/json','X-Control-Token':token},body:JSON.stringify(payload)});
  const data=await response.json(); if(!response.ok)throw new Error(data.error);
  state=data; message=payload.action==='save'?'JSON 저장 완료':''; render(); refreshImages();
 }catch(error){message=error.message; $('message').textContent=message; $('message').className='error';}
 finally{busy=false;}
}
function nativePoint(event,element,size) {
 const rect=element.getBoundingClientRect();
 return [(event.clientX-rect.left)/rect.width*size[0],(event.clientY-rect.top)/rect.height*size[1]];
}
function marks(side,size) {
 const svg=$(side+'Marks'); svg.replaceChildren(); if(!size)return;
 svg.setAttribute('viewBox',`0 0 ${size[0]} ${size[1]}`);
 const points=state.points.map((pair,i)=>[pair[side==='rgb'?0:1],String(i+1)]);
 if(side==='rgb'&&state.pending)points.push([state.pending,'?']);
 for(const [point,label] of points) {
  const circle=document.createElementNS('http://www.w3.org/2000/svg','circle');
  for(const [key,value] of Object.entries({cx:point[0],cy:point[1],r:size[0]*.008,fill:'#00ffe1',stroke:'#082d38','stroke-width':size[0]*.002}))circle.setAttribute(key,value);
  const text=document.createElementNS('http://www.w3.org/2000/svg','text');
  for(const [key,value] of Object.entries({x:point[0]+size[0]*.012,y:point[1],fill:'#00ffe1','font-size':size[0]*.035,'paint-order':'stroke',stroke:'#082d38','stroke-width':size[0]*.0015}))text.setAttribute(key,value);
  text.textContent=label; svg.append(circle,text);
 }
}
function render() {
 $('message').textContent=message||state.error||(state.frozen?'프레임 정지됨 · 대응점을 클릭하세요':'실시간 · 점을 찍기 전에 프레임을 정지하세요');
 $('message').className=state.error||message&&message!=='JSON 저장 완료'?'error':'';
 for(const side of ['rgb','thermal']){const size=state[side+'_size']; $(side+'Size').textContent=size?size.join(' × '):'수신 대기'; marks(side,size);}
 $('nextClick').textContent=state.pending?'다음: 열화상에서 같은 지점을 클릭하세요.':'다음: RGB에서 기준점을 클릭하세요.';
 $('freeze').disabled=state.frozen||!state.rgb_size; $('live').disabled=!state.frozen;
 $('compute').disabled=state.points.length<4||!!state.pending; $('save').disabled=!state.calibration||!!state.error;
 $('points').replaceChildren();
 state.points.forEach((pair,index)=>{
  const tr=document.createElement('tr'), error=state.calibration?.errors_px[index];
  for(const value of [index+1,pair[0].map(v=>v.toFixed(2)).join(', '),pair[1].map(v=>v.toFixed(2)).join(', '),error==null?'—':error.toFixed(3)]){const td=document.createElement('td');td.textContent=value;tr.append(td);}
  const td=document.createElement('td'),button=document.createElement('button');button.textContent='삭제';button.setAttribute('aria-label',`${index+1}번 대응점 삭제`);button.onclick=()=>api({action:'delete',index});td.append(button);tr.append(td);$('points').append(tr);
 });
 $('overlay').hidden=!state.calibration;
 $('errorSummary').textContent=state.calibration?`RMS ${state.calibration.rms_error_px.toFixed(3)} 열화상 픽셀 · 최대 ${Math.max(...state.calibration.errors_px).toFixed(3)} px · 시각 차이 ${Math.abs(state.skew_s??0).toFixed(3)}초`:'변환을 계산하면 RGB 50% + 열화상 50%를 표시합니다.';
 $('output').textContent='저장 경로: '+state.output;
}
function refreshImages(){
 if(!state?.rgb_size)return;
 for(const side of ['rgb','thermal',...(state.calibration?['overlay']:[])]){
  const img=$(side);if(img.dataset.loading==='1')continue;
  img.dataset.loading='1';img.onload=img.onerror=()=>{img.dataset.loading='0'};img.src=`/${side}.jpg?t=${Date.now()}`;
 }
}
for(const action of ['freeze','live','undo','reset','compute','save'])$(action).onclick=()=>api({action});
for(const side of ['rgb','thermal'])$(side).onclick=event=>{
 if(!state?.frozen){$('message').textContent='먼저 프레임을 정지하세요.';return;}
 api({action:'point',side,point:nativePoint(event,$(side),state[side+'_size'])});
};
$('load').onchange=async event=>{const file=event.target.files[0];if(!file)return;try{await api({action:'load',data:JSON.parse(await file.text())});}catch(error){$('message').textContent=error.message;}};
$('zoom').oninput=event=>{const value=event.target.value;$('zoomValue').textContent=value+'%';for(const side of ['rgb','thermal'])$(side+'Picture').style.width=value+'%';};
async function poll(){
 try{
  if(!token)token=(await(await fetch('/api/session')).json()).token;
  if(!busy){const response=await fetch('/api/state');if(!response.ok)throw new Error('보정 서버 연결 오류');state=await response.json();render();if(!state.frozen||!$('rgb').src)refreshImages();}
 }catch(error){$('message').textContent=error.message;$('message').className='error';}
 setTimeout(poll,400);
}
poll();
