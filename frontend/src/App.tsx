import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Activity, ArrowRight, Braces, Camera, Check, ShieldCheck, ChevronDown, CircleAlert, Download, Expand, Hand, History, Layers3, Radio, RotateCcw, Send, Settings2, Wind, Wifi, WifiOff } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Slider } from '@/components/ui/slider'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import type { ControllerState, FusionDecision, LogRow, Move } from './types'
import FusionPanel from './components/FusionPanel'

const names = Array.from({length: 6}, (_, i) => `L${i + 1}`)
const degrees = (n: number | null | undefined) => n == null ? '—' : `${Number(n.toFixed(1))}°`
const movesText = (moves: Move[]) => moves.map(m => `${m.louver} ${degrees(m.opening_deg)}`).join(' · ') || '없음'
const timeText = (value: string) => new Date(value).toLocaleTimeString('en-GB', {hour12: false})
const phaseText: Record<string, string> = {moving_estimate: '이동 중 · 추정', settling: '안정화 대기', ready_estimate: '다음 명령 대기', error: '제어 오류'}
const privacyText: Record<string, string> = {pixelate: '모자이크', schematic: '도식만', off: '미리보기 꺼짐', full: '원본(보정용)'}
const reasonText: Record<string, string> = {confirming_candidate: '구역 확정 대기', candidate_confirmed: '구역 선택 확정', sector_held: '선택 구역 유지', no_valid_observation: '유효 표식 대기', observation_timeout: '표식 유실', direction_undefined_near_origin: '중심부 · 방향 미정'}
const errorText: Record<string, string> = {'Manual lease expired; submit target again': '유지 시간이 만료됐어요. 각도를 다시 적용해 주세요.', 'Switch to manual mode before setting a target': '실제 제어 모드를 수동으로 전환한 뒤 적용해 주세요.', 'Controller unavailable': '제어기를 사용할 수 없습니다.', 'This louver has no GPIO mapping': '이 루버는 GPIO 연결이 설정되지 않았습니다.'}
function resultText(row: Pick<LogRow, 'status' | 'dry_run' | 'writes_performed'>) {
 if (row.status === 'blocked_missing_calibration') return row.dry_run ? '모의 처리 · 보정 대기' : '보정 미설정 · 차단'
 if (row.status === 'written_no_position_feedback') return `출력 ${row.writes_performed}건 · 피드백 없음`
 if (row.status === 'would_write') return '모의 처리 완료'
 if (row.status === 'simulated_unmapped') return '모의 처리 완료 · 실제 출력 없음'
 if (row.status === 'skipped_unmapped') return '미연결 채널 제외'
 return row.dry_run ? '모의 처리' : row.status
}
function outputText(s: ControllerState | null, name: string) {
 const output = s?.louver_outputs?.[name]
 if (output?.output_mode === 'hardware') return '실제 출력 · 위치 피드백 없음'
 if (output?.status === 'blocked_missing_calibration') return '모의 실행 · 보정 대기'
 return '모의 실행 · 실제 출력 없음'
}
function Pill({children, tone = 'neutral'}: {children: ReactNode; tone?: string}) {
 return <Badge variant="outline" className={`status-pill tone-${tone}`}>{children}</Badge>
}
function SectionTitle({icon, title, aside}: {icon: ReactNode; title: string; aside?: ReactNode}) {
 return <div className="section-title"><h2>{icon}{title}</h2>{aside}</div>
}

export default function App() {
 const [state, setState] = useState<ControllerState | null>(null)
 const [connected, setConnected] = useState(false)
 const [tab, setTab] = useState('monitor')
 const [selected, setSelected] = useState('L1')
 const [drafts, setDrafts] = useState<Record<string, string>>(Object.fromEntries(names.map(n => [n, '60'])))
 const [modeChoice, setModeChoice] = useState<string | null>(null)
 const [busy, setBusy] = useState(false)
 const [feedback, setFeedback] = useState<{text: string; error?: boolean} | null>(null)
 const [applied, setApplied] = useState<Move | null>(null)
 const [detail, setDetail] = useState<{title: string; value: unknown} | null>(null)
 const [logsOpen, setLogsOpen] = useState(false)
 const [logRows, setLogRows] = useState<LogRow[]>([])
 const [logBefore, setLogBefore] = useState<number | null>(null)
 const [logTotal, setLogTotal] = useState(0)
 const [logPruned, setLogPruned] = useState(0)
 const [logLoading, setLogLoading] = useState(false)
 const [logError, setLogError] = useState('')
 const [imageError, setImageError] = useState(false)
 const [streamKey, setStreamKey] = useState(0)
 const token = useRef<string | null>(null)
 const activeLease = useRef(false)
 const connectedRef = useRef(false)

 function accept(s: ControllerState) {connectedRef.current = true; setState(s); setConnected(true)}
 async function post(path: string, body: unknown = {}) {
  const response = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Control-Token': token.current ?? ''}, body: JSON.stringify(body), signal: AbortSignal.timeout(4000)})
  const data = await response.json()
  if (response.status === 403) token.current = null
  if (!response.ok) throw new Error(errorText[data.error] ?? data.error ?? '요청을 처리하지 못했습니다.')
  return data as ControllerState
 }
 useEffect(() => {
  let disposed = false
  let timer: ReturnType<typeof setTimeout>
  const poll = async () => {
   try {
    if (!token.current) {
     const response = await fetch('/api/session', {signal: AbortSignal.timeout(3000)})
     if (!response.ok) throw new Error('세션 연결 실패')
     token.current = (await response.json()).token
    }
    const response = await fetch('/api/state', {signal: AbortSignal.timeout(3000)})
    if (!response.ok) throw new Error('상태 조회 실패')
    const data: ControllerState = await response.json()
    if (!disposed) accept(data)
   } catch {
    if (!disposed) {connectedRef.current = false; activeLease.current = false; setConnected(false); token.current = null}
   } finally {if (!disposed) timer = setTimeout(poll, 250)}
  }
  poll()
  const heartbeat = setInterval(async () => {
   if (activeLease.current && connectedRef.current && !document.hidden) {
    try {await post('/api/manual/heartbeat')} catch (e) {activeLease.current = false; setFeedback({text: (e as Error).message, error: true})}
   }
  }, 500)
  const releaseOnHide = () => {
   if (!activeLease.current || !token.current) return
   activeLease.current = false
   fetch('/api/manual/stop', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Control-Token': token.current}, body: '{}', keepalive: true}).catch(() => {})
  }
  const visibility = () => {if (document.hidden) releaseOnHide()}
  document.addEventListener('visibilitychange', visibility)
  window.addEventListener('pagehide', releaseOnHide)
  return () => {disposed = true; clearTimeout(timer); clearInterval(heartbeat); document.removeEventListener('visibilitychange', visibility); window.removeEventListener('pagehide', releaseOnHide)}
 }, [])
 const s = state
 const vision = s?.vision
 const decision = vision?.decision
 const physicalCount = names.filter(name => s?.louver_outputs?.[name]?.output_mode === 'hardware').length
 const usable = connected && !s?.error
 const manual = s?.control_mode === 'manual'
 const fresh = connected && !!vision && !vision.stale
 const previewFresh = connected && !!vision && !(vision.preview_stale ?? vision.stale)
 const computed = fresh ? vision?.computed_command : null
 const [min, max] = s?.limits[selected] ?? [0, 75]
 const draft = drafts[selected]
 const value = Number(draft)
 const valid = draft.trim() !== '' && Number.isFinite(value) && value >= min && value <= max
 const available = s?.available_louvers.includes(selected) ?? false
 const appliedStillActive = !!applied && !!s?.target && manual && s?.target?.louver === applied?.louver && s?.target?.opening_deg === applied?.opening_deg
 const previewDirty = !applied || applied.louver !== selected || applied.opening_deg !== value
 const appliedPose = applied ? s?.settled_estimate_deg[names.indexOf(applied.louver)] : null
 const appliedMove = s?.active_moves.find(m => m.louver === applied?.louver)
 const currentMode = manual ? '수동 제어' : s ? '자동 제어' : '확인 중'
 const desiredMode = modeChoice ?? s?.control_mode ?? 'manual'
 const lastAdapter = s?.adapter
 const lastRow = s?.recent_transmissions[0]
 const lastResult = lastRow ? resultText(lastRow) : '명령 대기'
 const recent = s?.recent_transmissions.slice(0, 3) ?? []
 const issue = !connected ? '제어기와 연결되지 않았습니다. 표시된 값은 마지막 수신 상태이며, 수동 목표는 유지 시간 만료 후 해제됩니다.' : s?.error ? `제어 오류: ${s.error}` : vision?.error ? `카메라 오류: ${vision.error} · 자동 모드에서는 유휴 각도를 요청합니다.` : null

 async function changeMode() {
  if (!usable || desiredMode === s?.control_mode) return
  setBusy(true)
  try {const data = await post('/api/control/mode', {mode: desiredMode}); activeLease.current = false; accept(data); setModeChoice(null); setFeedback({text: `${data.control_mode === 'auto' ? '자동' : '수동'} 모드로 전환했습니다. 진행 중인 배치는 마친 뒤 새 목표를 처리합니다.`})}
  catch (e) {setFeedback({text: (e as Error).message, error: true})}
  finally {setBusy(false)}
 }
 async function applyTarget() {
  if (!valid || !usable || !manual || !available) return
  const request = {louver: selected, opening_deg: value}
  setBusy(true)
  try {const data = await post('/api/manual/target', request); accept(data); activeLease.current = true; setApplied(request); setFeedback({text: `${selected} ${degrees(value)} 요청을 접수했습니다. 실제 위치 확인을 의미하지 않습니다.`})}
  catch (e) {activeLease.current = false; setFeedback({text: (e as Error).message, error: true})}
  finally {setBusy(false)}
 }
 async function release() {
  setBusy(true); activeLease.current = false
  try {accept(await post('/api/manual/stop')); setFeedback({text: '수동 목표를 해제했습니다. 진행 중인 배치 이후 유휴 각도로 돌아갑니다.'})}
  catch (e) {setFeedback({text: (e as Error).message, error: true})}
  finally {setBusy(false)}
 }
 async function loadLogs(before?: number, append = false) {
  setLogLoading(true); setLogError('')
  try {
   const response = await fetch(`/api/logs?limit=50${before == null ? '' : `&before=${before}`}`, {signal: AbortSignal.timeout(4000)})
   if (!response.ok) throw new Error('로그를 불러오지 못했습니다.')
   const data = await response.json()
   setLogRows(old => append ? [...old, ...data.items] : data.items); setLogTotal(data.retained ?? data.total); setLogPruned(data.pruned ?? 0); setLogBefore(data.next_before)
  } catch (e) {setLogError((e as Error).message)} finally {setLogLoading(false)}
 }
 async function openLog(row: LogRow) {
  try {
   const response = await fetch(`/api/logs?before=${row.id}&limit=1`, {signal: AbortSignal.timeout(4000)})
   if (!response.ok) throw new Error('원본 로그를 불러오지 못했습니다.')
   const data = await response.json()
   if (!data.items[0]) throw new Error('보관 한도로 정리된 로그입니다. 최신 기록을 확인해 주세요.')
   setDetail({title: `전송 처리 #${row.id} · 원본 JSON`, value: data.items[0]})
  } catch (e) {setFeedback({text: (e as Error).message, error: true})}
 }
 const phase = phaseText[s?.phase ?? ''] ?? '상태 확인 중'
 function angleStatus(name: string, i: number) {
  const move = s?.active_moves.find(m => m.louver === name)
  if (!connected) return '연결 확인'
  if (s?.error) return '제어 오류'
  if (move) return phaseText[s?.phase ?? ''] ?? '처리 중'
  if (s?.settled_estimate_deg[i] == null) return '초기화 대기'
  if (Math.abs((s.requested_command?.louver_deg[i] ?? s.settled_estimate_deg[i]!) - s.settled_estimate_deg[i]!) >= s.angle_deadband_deg) return '실행 대기'
  return '정착 추정'
 }
 function logTable(rows: LogRow[], detailed = false) {
  return <Table className="log-table"><TableHeader><TableRow><TableHead>시간</TableHead><TableHead>대상 루버 · 명령 각도</TableHead>{detailed && <TableHead>요청 출처</TableHead>}<TableHead>전송 처리 결과</TableHead><TableHead className="text-right"><span className="sr-only">상세 보기</span></TableHead></TableRow></TableHeader><TableBody>{rows.length ? rows.map(row => <TableRow key={row.id}><TableCell className="mono">{timeText(row.recorded_at)}</TableCell><TableCell className="font-medium">{movesText(row.moves)}</TableCell>{detailed && <TableCell>{row.source_mode === 'manual_web' ? '수동' : '카메라 자동'}</TableCell>}<TableCell><span className={`log-result ${row.dry_run ? 'text-muted-foreground' : 'text-primary'}`}>{row.dry_run ? <Layers3 size={13}/> : <Send size={13}/>} {resultText(row)}{row.channel_results?.some(r => r.dry_run) && !row.dry_run ? ' · 모의 채널 포함' : ''}</span></TableCell><TableCell className="text-right"><Button variant="ghost" size="sm" className="json-button" aria-label={`전송 ${row.id} 원본 JSON`} onClick={() => openLog(row)}><Braces size={14}/></Button></TableCell></TableRow>) : <TableRow><TableCell colSpan={detailed ? 5 : 4} className="empty-row">아직 전송 처리 기록이 없습니다.</TableCell></TableRow>}</TableBody></Table>
 }
 const snapshot = () => setDetail({title: '제어 데이터 · 원본 JSON', value: {computed: vision?.computed_command, requested: s?.requested_command, batch: s?.last_batch, adapter: lastAdapter, vision, position_feedback: false}})

 return <div className={`app-shell${decision?.policy === 'yolo26n_thermal_v3' ? ' fusion-layout' : ''}`}>
  <header className="app-header"><div className="brand"><div className="brand-icon"><Wind size={22}/></div><div><h1>루버 제어</h1><span>Raspberry Pi · 운영 대시보드</span></div></div>
   <div className="header-status"><Pill tone={connected ? 'green' : 'red'}>{connected ? <Wifi size={13}/> : <WifiOff size={13}/>} {connected ? '제어기 연결됨' : '연결 끊김'}</Pill><Pill tone="blue">{manual ? <Hand size={13}/> : <Radio size={13}/>} {currentMode}</Pill><Pill tone={s?.dry_run === false ? 'red' : 'amber'}><Layers3 size={13}/>{!s ? '출력 확인 중' : s.dry_run === false ? `서보 ${physicalCount}개 실제 출력` : '모의 실행'}</Pill></div>
  </header>
  <main className="dashboard">
   <Tabs value={tab} onValueChange={setTab} className="dashboard-tabs">
    <div className="toolbar"><TabsList aria-label="운영 화면"><TabsTrigger value="monitor"><Activity size={15}/>실시간 모니터링</TabsTrigger><TabsTrigger value="manual"><Settings2 size={15}/>수동 제어</TabsTrigger></TabsList>
     <div className="mode-control"><span>제어 모드</span><div className="select-wrap"><select aria-label="전환할 제어 모드" value={desiredMode} disabled={!usable || !vision || busy} onChange={e => setModeChoice(e.target.value)}><option value="manual">수동</option><option value="auto">자동</option></select><ChevronDown size={13}/></div><Button variant={desiredMode !== s?.control_mode ? 'default' : 'outline'} size="sm" disabled={!usable || !vision || busy || desiredMode === s?.control_mode} onClick={changeMode}>모드 전환</Button></div>
    </div>
    {issue && <div className="issue-banner" role="alert"><CircleAlert size={15}/><span>{issue}</span></div>}
    <div className="flow-strip" aria-label="카메라에서 명령 전송까지의 처리 흐름">
     <div className="flow-step"><span className="step-icon"><Camera size={17}/></span><div><span>01 카메라 입력</span><strong>{!vision ? '카메라 미사용' : !connected ? '연결 확인 필요' : vision.error ? '입력 오류' : !previewFresh ? '입력 갱신 대기' : `${vision.processing_fps.toFixed(1)} FPS · 수신 중`}</strong></div></div><ArrowRight className="flow-arrow"/>
     <div className="flow-step"><span className="step-icon"><Expand size={17}/></span><div><span>02 인식 결과</span><strong>{fresh && decision?.selected_sector ? `${decision.selected_sector} 선택` : '유효 구역 대기'}</strong></div></div><ArrowRight className="flow-arrow"/>
     <div className="flow-step"><span className="step-icon"><Wind size={17}/></span><div><span>03 각도 산출{manual ? ' · 자동 미적용' : ''}</span><strong>{computed?.target_louver ? `${computed.target_louver} ${degrees(computed.louver_deg[names.indexOf(computed.target_louver)])}` : computed ? '유휴 각도 산출' : '산출값 대기'}</strong></div></div><ArrowRight className="flow-arrow"/>
     <div className="flow-step"><span className="step-icon"><Send size={17}/></span><div><span>04 명령 전송 {s?.dry_run ? '· 모의' : ''}</span><strong>{!connected ? '상태 확인 필요' : lastResult}</strong></div></div>
    </div>
    {decision?.policy === 'yolo26n_thermal_v3' && <FusionPanel decision={decision as unknown as FusionDecision} fresh={fresh} automatic={!manual}/>}
    <TabsContent value="monitor" forceMount className="view-panel monitor-view">
     <Card className="camera-card"><SectionTitle icon={<Camera size={16}/>} title={`카메라 · 감지 영역${vision?.privacy ? ` · ${privacyText[vision.privacy.preview]}${vision.privacy.sensor === 'thermal' ? ' · 열화상' : ''}` : ''}`} aside={<Pill tone={previewFresh && !imageError ? 'green' : 'neutral'}><span className="status-dot"/>{!vision ? '미사용' : !connected ? '연결 끊김' : imageError ? '영상 연결 오류' : !previewFresh ? '갱신 대기' : '실시간'}</Pill>}/>
      <div className="video-frame">{vision?.privacy?.preview === 'off' ? <div className="video-empty"><ShieldCheck size={30}/><strong>프라이버시 모드 · 영상 미리보기 꺼짐</strong><span>인식은 계속 동작하며, 좌표와 구역 명령만 표시됩니다.</span></div> : vision ? <img key={streamKey} src="/stream.mjpg" alt="카메라 영상, 감지된 표식과 6개 방향 구역" onError={() => setImageError(true)} onLoad={() => setImageError(false)}/> : <div className="video-empty"><Camera size={30}/><strong>카메라 입력이 없습니다</strong><span>카메라를 사용하는 서버에서 영상이 표시됩니다.</span></div>}
       {vision && vision.privacy?.preview !== 'off' && (!previewFresh || imageError) && <div className="video-overlay"><span>{!connected ? '연결 끊김 · 마지막 영상' : vision.error ? '카메라 입력 오류' : imageError ? '영상 연결 오류' : vision.status === 'ended' ? '입력 종료 · 마지막 영상' : '영상 갱신 대기'}</span>{imageError && <Button variant="secondary" size="sm" onClick={() => {setImageError(false); setStreamKey(v => v + 1)}}>영상 재연결</Button>}</div>}
       <span className="video-label">RGB · 가상 구역 S1–S6</span>
      </div>
      <div className="camera-footer"><div><span>선택 방향</span><strong>{fresh ? decision?.selected_sector ?? '미확정' : '—'}</strong></div><div><span>감지 상태</span><strong>{!previewFresh ? '입력 대기' : !fresh ? '인식 지연 · 제어 미사용' : reasonText[decision?.reason ?? ''] ?? '인식 처리 중'}</strong></div><div><span>프레임 경과</span><strong>{vision?.frame_age_s == null ? '—' : `${vision.frame_age_s.toFixed(2)}초`}</strong></div></div>
     </Card>
     <Card className="angle-card"><SectionTitle icon={<Wind size={16}/>} title="루버별 각도" aside={<Button variant="ghost" size="sm" onClick={snapshot}><Braces size={14}/>원본</Button>}/>
      <div className="angle-table-wrap"><Table className="angle-table"><TableHeader><TableRow><TableHead>루버</TableHead><TableHead>영상 산출</TableHead><TableHead>명령값</TableHead><TableHead>정착 추정</TableHead><TableHead>출력 / 처리 상태</TableHead></TableRow></TableHeader><TableBody>{names.map((name, i) => <TableRow key={name} data-selected={fresh && computed?.target_louver === name}><TableCell className="font-semibold">{name}</TableCell><TableCell className={fresh && computed?.target_louver === name ? 'text-primary font-semibold' : ''}>{degrees(computed?.louver_deg[i])}</TableCell><TableCell className="font-medium">{degrees(s?.requested_command?.louver_deg[i])}</TableCell><TableCell className="text-muted-foreground">{degrees(s?.settled_estimate_deg[i])}</TableCell><TableCell><span className={s?.active_moves.some(m => m.louver === name) ? 'text-primary font-medium' : 'text-muted-foreground'}>{outputText(s, name)}<br/>{angleStatus(name, i)}</span></TableCell></TableRow>)}</TableBody></Table></div>
      <div className="angle-note"><CircleAlert size={13}/><span>실측 피드백 없음 · 정착값은 시간 기반 추정</span></div>
      <div className="schedule-summary"><div><span>{phase}</span><strong>{movesText(s?.active_moves ?? [])}</strong></div><div className="text-right"><span>다음 배치까지</span><strong>{s?.next_batch_in_s ? `${s.next_batch_in_s.toFixed(2)}초` : '대기 중'}</strong></div></div>
     </Card>
    </TabsContent>
    <TabsContent value="manual" forceMount className="view-panel manual-view">
     <Card className="manual-card"><SectionTitle icon={<Settings2 size={16}/>} title="루버 각도 조정" aside={<Pill>{manual ? '수동 모드' : '자동 모드 · 입력 잠금'}</Pill>}/>
      <div className="manual-body"><div className="outlet-select"><span className="field-label">대상 루버</span><div className="outlet-buttons" role="group" aria-label="대상 루버 선택">{names.map(name => <Button key={name} variant={selected === name ? 'default' : 'outline'} aria-pressed={selected === name} disabled={!s?.available_louvers.includes(name)} onClick={() => setSelected(name)}>{name}</Button>)}</div><p>{outputText(s, selected)}<br/>한 번에 한 루버를 조작합니다.<br/>나머지 루버는 설정된 유휴 각도를 요청합니다.</p></div>
       <div className="angle-editor"><div className="editor-heading"><label htmlFor="angle-input">입력 각도</label><Pill tone={previewDirty ? 'amber' : 'neutral'}>{previewDirty ? '아직 적용하지 않음' : '최근 요청과 같음'}</Pill></div><div className="number-entry"><Input id="angle-input" aria-describedby="angle-help" type="number" min={min} max={max} step="1" value={draft} disabled={!usable || !manual || !available || busy} onChange={e => setDrafts(old => ({...old, [selected]: e.target.value}))}/><span>°</span></div>
        <Slider aria-label={`${selected} 입력 각도`} min={min} max={max} step={1} value={[valid ? value : min]} disabled={!usable || !manual || !available || busy || min === max} onValueChange={values => setDrafts(old => ({...old, [selected]: String(values[0])}))}/><div className="slider-limits"><span>{min}°</span><span>{max}°</span></div><p id="angle-help" className={!valid ? 'text-destructive' : 'text-muted-foreground'}>허용 범위 {min}–{max}° · 루버 개방각 기준</p>
        <div className="manual-actions"><Button disabled={!usable || !manual || !valid || !available || busy} onClick={applyTarget}><Check size={15}/>{busy ? '처리 중…' : '각도 적용'}</Button><Button variant="outline" disabled={!usable || !manual || busy || !s?.target} onClick={release}><RotateCcw size={14}/>목표 해제</Button></div>
       </div></div>
      <div className="manual-hint"><CircleAlert size={14}/>{manual ? '브라우저 창이 표시되는 동안 요청을 유지합니다. 브라우저를 숨기거나 연결이 끊기면 1.5초 후 목표가 해제됩니다.' : '수동 조작하려면 상단에서 수동을 선택하고 ‘모드 전환’을 눌러 주세요. 화면 탭 이동은 모드를 바꾸지 않습니다.'}</div>
     </Card>
     <Card className="apply-card"><SectionTitle icon={<Send size={16}/>} title="요청 · 적용 상태" aside={<Pill tone={s?.dry_run === false ? 'red' : 'amber'}>{s?.louver_outputs?.[selected]?.output_mode === 'hardware' ? `${selected} 실제 출력` : '모의 실행'}</Pill>}/>
      <div className="apply-state"><div><span>입력값 · {previewDirty ? '미적용' : '최근 요청과 동일'}</span><strong>{selected} <b>{valid ? degrees(value) : '입력 확인'}</b></strong></div><ArrowRight size={18}/><div><span>활성 수동 목표</span><strong>{s?.target ? `${s.target.louver} ${degrees(s.target.opening_deg)}` : '없음'}</strong></div></div>
      <dl className="applied-list"><div><dt>최근 적용 요청</dt><dd>{applied ? `${applied.louver} ${degrees(applied.opening_deg)}` : '이 브라우저에서 요청 없음'}</dd></div><div><dt>요청 상태</dt><dd>{!connected ? '확인 불가' : appliedStillActive ? appliedMove ? phase : appliedPose === applied?.opening_deg ? '정착 추정' : '실행 대기' : '활성 요청 없음'}</dd></div><div><dt>목표 유지 잔여</dt><dd>{s?.target ? `${s.lease_remaining_s.toFixed(1)}초 · 자동 갱신` : '—'}</dd></div><div><dt>진행 중인 배치</dt><dd>{movesText(s?.active_moves ?? [])}</dd></div><div><dt>선택 채널 출력</dt><dd>{outputText(s, selected)}</dd></div><div><dt>실제 위치</dt><dd className="text-muted-foreground">알 수 없음 · 각도 피드백 없음</dd></div></dl>
      <div className="apply-result"><span>최근 어댑터 처리</span><strong>{lastResult}</strong><small>{s?.dry_run === false ? '출력 성공은 실제 도달 각도를 보장하지 않습니다.' : '명령을 모의 처리하며 모터로 출력하지 않습니다.'}</small></div>
     </Card>
    </TabsContent>
    <Card className="logs-card"><SectionTitle icon={<History size={16}/>} title="최근 전송 로그" aside={<div className="log-toolbar"><span className="text-muted-foreground">배치 {s?.transmission_count ?? 0}건</span><Button variant="ghost" size="sm" onClick={() => {setLogsOpen(true); loadLogs()}}>전체 로그<ArrowRight size={13}/></Button><Button variant="outline" size="sm" onClick={snapshot}><Braces size={14}/>원본 JSON</Button></div>}/>{logTable(recent)}</Card>
    <div className="dashboard-footer"><span><span className={`footer-dot ${usable ? 'online' : ''}`}/>{!connected ? '연결 재시도 중' : `${s?.output_backend === 'gpio' ? 'GPIO / lgpio' : 'PCA9685'} · 배치 간격 ${s?.batch_interval_s.toFixed(2)}초 · 실제 각도 피드백 없음`}</span>{feedback ? <span role={feedback.error ? 'alert' : 'status'} className={`footer-feedback ${feedback.error ? 'text-destructive' : 'text-primary'}`} title={feedback.text}><span>{feedback.text}</span><button aria-label="알림 닫기" onClick={() => setFeedback(null)}>×</button></span> : <span>탭 이동 시 제어 모드 유지 · 방향 매핑 보정 전</span>}</div>
   </Tabs>
  </main>
  <Dialog open={logsOpen} onOpenChange={setLogsOpen}><DialogContent className="logs-dialog"><DialogHeader><DialogTitle>전체 전송 처리 로그</DialogTitle><DialogDescription>현재 세션 보관 {logTotal}건 · 자동 정리 {logPruned}건. 모의 실행은 실제 전송이 아닙니다.</DialogDescription></DialogHeader><p className="text-xs text-muted-foreground">로그는 용량 제한에 따라 순환 저장됩니다. 전체 저장은 현재 남아 있는 기록만 포함하며 시간은 브라우저의 현지 시각입니다.</p><div className="dialog-toolbar"><Button variant="outline" size="sm" disabled={logLoading} onClick={() => loadLogs()}><RotateCcw size={14}/>최신 기록</Button><Button variant="outline" size="sm" asChild><a href="/api/logs/transmissions.jsonl" download><Download size={14}/>전체 JSONL 저장</a></Button></div>{logError && <p role="alert" className="text-destructive">{logError}</p>}<div className="dialog-scroll">{logTable(logRows, true)}{logBefore !== null && <Button variant="outline" className="load-more" disabled={logLoading} onClick={() => loadLogs(logBefore, true)}>{logLoading ? '불러오는 중…' : '이전 기록 50건 더 보기'}</Button>}</div></DialogContent></Dialog>
  <Dialog open={detail !== null} onOpenChange={open => {if (!open) setDetail(null)}}><DialogContent className="json-dialog"><DialogHeader><DialogTitle>{detail?.title}</DialogTitle><DialogDescription>산출값 → 요청 명령 → 배치 → 어댑터 처리 결과. 실측 각도는 제공되지 않습니다.</DialogDescription></DialogHeader><pre className="json-view">{JSON.stringify(detail?.value, null, 2)}</pre></DialogContent></Dialog>
 </div>
}
