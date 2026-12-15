import { Card } from '@/components/ui/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import type { FusionDecision } from '@/types'

const number = (value: number | null | undefined, digits = 2) => value == null ? '—' : value.toFixed(digits)
const modes: Record<string, string> = { idle: '대기', single: '1인 직접 송풍', thermal: '다인 온도·대기 배분', diffuse: '전체 확산 송풍' }
const reasons: Record<string, string> = {
 no_confirmed_targets: '확정 대상 없음', allocation_blocked: '온도 배분 중단', five_or_six_occupied_sectors: '5~6개 구역 점유',
 single_target_direct: '1인 위치 추적', sector_confirming: '구역 안정화 대기', mode_changed: '인원수·모드 전환',
 selected_target_lost: '선택 대상 소실 · 빈자리 재배분', vacancy_refilled: '빈자리 재배분', periodic_priority_allocation: '주기 점수 재배분',
 following_selected_targets: '선택 ID 이동 추종', holding_allocation: '선택 유지 중',
}
export default function FusionPanel({decision, fresh, automatic}: {decision: FusionDecision; fresh: boolean; automatic: boolean}) {
 return <Card className="fusion-card">
  <div className="section-title"><h2>통합 송풍 정책</h2><span>{fresh ? modes[decision.integrated_mode] : '입력 갱신 대기'}{!automatic ? ' · 자동 미적용' : ''} · <a href="/api/logs/decisions.jsonl" download>정책 로그 JSONL</a></span></div>
  <div className="fusion-summary"><span>확정 인원 <strong>{decision.person_count}명</strong></span><span>실제 점유 <strong>{decision.occupied_sectors.join(', ') || '없음'}</strong></span><span>선택 구역 <strong>{fresh ? decision.active_sectors.join(', ') || '없음' : '—'}</strong></span><span>다음 점수 배분 <strong>{number(decision.next_allocation_in_s, 1)}초</strong></span></div>
  <p className="fusion-reason">{reasons[decision.reason] || decision.reason} · 재배분 {decision.allocation_interval_s}초 / 최소 유지 {decision.min_airflow_s}초 / 대기 환산 {decision.wait_scale_s}초</p>
  {decision.allocation_error && <p className="issue-banner" role="alert">온도 배분 중단: {decision.allocation_error} · 유휴 각도 요청</p>}
  <p className="fusion-reason">센서 대응: {decision.thermal_sync?.status} · 시각 차이 {number(decision.thermal_sync?.skew_s, 3)}초{decision.thermal_sync?.error ? ` · ${decision.thermal_sync.error}` : ''}</p>
  <div className="fusion-table"><Table><TableHeader><TableRow><TableHead>ID · 추적 상태</TableHead><TableHead>실제 / 안정 구역</TableHead><TableHead>대표 온도</TableHead><TableHead>대기 / 산정 대기</TableHead><TableHead>온도 점수 Ni</TableHead><TableHead>대상 점수 Pi</TableHead><TableHead>송풍·측정 상태</TableHead></TableRow></TableHeader><TableBody>{decision.targets.map(t => <TableRow key={t.track_id}><TableCell>{t.track_id} · {t.state}</TableCell><TableCell>{t.observed_sector || '—'} / {t.selected_sector || '—'}</TableCell><TableCell>{fresh ? number(t.temperature_c) : '—'} °C</TableCell><TableCell>{number(t.wait_s, 1)} / {number(t.allocation_wait_s, 1)}초</TableCell><TableCell>{number(t.normalized_temperature)}</TableCell><TableCell>{number(t.priority_score)}</TableCell><TableCell>{fresh && automatic && t.receiving_airflow ? '송풍 요청 중' : '대기'} · {t.temperature_status}</TableCell></TableRow>)}</TableBody></Table></div>
  <div className="fusion-sector-scores">{Object.entries(decision.sector_scores).map(([sector, score]) => <span key={sector} data-selected={fresh && decision.active_sectors.includes(sector)}><strong>{sector}</strong> {number(score)} · 최장 산정 대기 {number(decision.sector_oldest_wait_s[sector], 1)}초</span>)}</div>
  <p className="fusion-reason">Pi = Ni + 산정 대기 / {decision.wait_scale_s}. 송풍 선택 직후 대기는 0으로 초기화됩니다. 표시 점수는 해당 프레임의 선택 전 산정값입니다. 위치·실제 풍량 피드백은 없습니다.</p>
 </Card>
}
