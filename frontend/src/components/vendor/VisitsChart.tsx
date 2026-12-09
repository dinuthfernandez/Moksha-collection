import type { VisitStats } from '../../api/vendors'

export default function VisitsChart({ stats }: { stats: VisitStats }) {
  const max = Math.max(1, ...stats.daily.map((day) => day.visits))
  return (
    <section className="vendor-card">
      <div className="vendor-section-head"><div><span className="vendor-eyebrow">Store traffic</span><h2>Visits over time</h2></div><strong>{stats.total.toLocaleString()} total visits</strong></div>
      <p className="vendor-muted">Last 30 days · UTC · one visit per browser session, not unique customers</p>
      <div className="vendor-chart" role="img" aria-label={`Store visits during the last 30 days. Total tracked visits: ${stats.total}.`}>
        {stats.daily.map((day) => (
          <div className="vendor-chart-column" key={day.date} title={`${day.date}: ${day.visits} visits`}>
            <div className="vendor-chart-bar" style={{ height: `${Math.max(day.visits ? 4 : 0, day.visits / max * 100)}%` }} />
          </div>
        ))}
      </div>
      <div className="vendor-chart-labels"><span>{stats.daily[0]?.date}</span><span>{stats.daily[stats.daily.length - 1]?.date}</span></div>
      <details><summary>View daily visit counts</summary><ul className="vendor-days">{stats.daily.map((day) => <li key={day.date}>{day.date}: {day.visits}</li>)}</ul></details>
    </section>
  )
}
