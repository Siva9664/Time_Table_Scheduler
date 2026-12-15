import React, { useState } from 'react';
import {
  AlertOctagon, AlertTriangle, CheckCircle2, ChevronDown, ChevronRight, Info, Lightbulb, ShieldAlert,
} from 'lucide-react';

/* Shared, presentation-only components for scheduling intelligence:
   feasibility reports, validation diagnostics, quality scores, lifecycle
   status and timetable comparisons. They only render data returned by the
   API and never make decisions themselves. */

export const STATUS_STYLES = {
  draft: 'bg-slate-100 text-slate-700 ring-slate-200',
  published: 'bg-emerald-100 text-emerald-800 ring-emerald-200',
  archived: 'bg-zinc-100 text-zinc-500 ring-zinc-200',
};

export function StatusBadge({ status }) {
  const s = status || 'draft';
  return (
    <span
      data-testid="status-badge"
      className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold capitalize ring-1 ${STATUS_STYLES[s] || STATUS_STYLES.draft}`}
    >
      {s}
    </span>
  );
}

const FEASIBILITY_META = {
  invalid_input: { label: 'Invalid input', tone: 'red', icon: AlertOctagon, text: 'The academic data is incomplete or inconsistent. Fix the items below before generating.' },
  proven_infeasible: { label: 'Proven infeasible', tone: 'red', icon: ShieldAlert, text: 'A mandatory requirement cannot be met with the current resources. No timetable can satisfy every rule.' },
  potential_shortage: { label: 'Potential shortage', tone: 'amber', icon: AlertTriangle, text: 'A timetable may exist, but some resources are nearly exhausted.' },
  feasibility_unknown: { label: 'No blocking issue found', tone: 'blue', icon: Info, text: 'All necessary checks pass. The solver decides whether a timetable exists.' },
  known_feasible: { label: 'Known feasible', tone: 'green', icon: CheckCircle2, text: 'A valid timetable was found.' },
};

const TONES = {
  red: 'border-red-200 bg-red-50 text-red-900',
  amber: 'border-amber-200 bg-amber-50 text-amber-900',
  blue: 'border-sky-200 bg-sky-50 text-sky-900',
  green: 'border-emerald-200 bg-emerald-50 text-emerald-900',
};

const SEVERITY_META = {
  invalid_input: { label: 'Invalid input', cls: 'bg-red-100 text-red-800' },
  proven_infeasible: { label: 'Blocking', cls: 'bg-red-100 text-red-800' },
  potential_shortage: { label: 'At risk', cls: 'bg-amber-100 text-amber-800' },
  info: { label: 'Info', cls: 'bg-slate-100 text-slate-700' },
  error: { label: 'Error', cls: 'bg-red-100 text-red-800' },
  warning: { label: 'Warning', cls: 'bg-amber-100 text-amber-800' },
};

function SeverityPill({ severity }) {
  const meta = SEVERITY_META[severity] || SEVERITY_META.info;
  return <span className={`shrink-0 rounded px-1.5 py-0.5 text-[11px] font-semibold uppercase tracking-wide ${meta.cls}`}>{meta.label}</span>;
}

function Section({ title, count, children, defaultOpen = true }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className="border-t border-slate-100 pt-3">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="flex w-full items-center gap-2 text-left text-sm font-semibold text-slate-700">
        {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
        {title}
        {count !== undefined && <span className="rounded-full bg-slate-100 px-2 text-xs text-slate-600">{count}</span>}
      </button>
      {open && <div className="mt-2">{children}</div>}
    </div>
  );
}

export function FeasibilityReport({ report, compact = false }) {
  if (!report) return null;
  const meta = FEASIBILITY_META[report.status] || FEASIBILITY_META.feasibility_unknown;
  const Icon = meta.icon;
  const issues = report.issues || [];
  const pools = (report.subject_pools || []).filter((p) => p.eligible_faculty <= 3 || p.required_periods > p.faculty_capacity * 0.8);
  const metrics = report.metrics || {};
  return (
    <section aria-label="Feasibility report" data-testid="feasibility-report" className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className={`flex items-start gap-3 rounded-xl border p-3 ${TONES[meta.tone]}`}>
        <Icon className="mt-0.5 shrink-0" size={20} aria-hidden="true" />
        <div className="min-w-0">
          <div className="font-semibold">{meta.label}</div>
          <p className="text-sm opacity-90">{report.headline || meta.text}</p>
        </div>
      </div>

      {!compact && metrics && Object.keys(metrics).length > 0 && (
        <dl className="mt-3 grid grid-cols-2 gap-2 text-xs sm:grid-cols-4">
          {[
            ['Classes', metrics.classes],
            ['Class periods / week', metrics.class_periods_required],
            ['Faculty periods / week', metrics.faculty_periods_required],
            ['Lab blocks', metrics.lab_blocks],
            ['Combined groups', metrics.combined_groups],
            ['Existing commitments', metrics.existing_commitments],
          ].filter(([, v]) => v !== undefined).map(([k, v]) => (
            <div key={k} className="rounded-lg bg-slate-50 p-2">
              <dt className="text-slate-500">{k}</dt>
              <dd className="text-base font-semibold text-slate-800">{v}</dd>
            </div>
          ))}
        </dl>
      )}

      {issues.length > 0 && (
        <Section title="Findings" count={issues.length}>
          <ul className="space-y-2">
            {issues.map((issue) => (
              <li key={issue.id} className="rounded-lg border border-slate-100 p-3">
                <div className="flex items-start gap-2">
                  <SeverityPill severity={issue.severity} />
                  <p className="text-sm text-slate-800 break-words">{issue.message}</p>
                </div>
                {(issue.expected !== undefined || issue.actual !== undefined) && (
                  <p className="mt-1 pl-1 text-xs text-slate-500">
                    Required: <b>{String(issue.expected)}</b> · Available: <b>{String(issue.actual)}</b>
                  </p>
                )}
                {issue.suggestions?.length > 0 && (
                  <ul className="mt-2 space-y-1 pl-1">
                    {issue.suggestions.map((s) => (
                      <li key={s} className="flex items-start gap-1.5 text-xs text-slate-600">
                        <Lightbulb size={13} className="mt-0.5 shrink-0 text-amber-500" aria-hidden="true" />{s}
                      </li>
                    ))}
                  </ul>
                )}
              </li>
            ))}
          </ul>
        </Section>
      )}

      {!compact && pools.length > 0 && (
        <Section title="Shared subject demand" count={pools.length} defaultOpen={false}>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[480px] text-left text-xs">
              <thead className="text-slate-500">
                <tr><th className="py-1">Subject</th><th>Classes</th><th>Required</th><th>Eligible faculty</th><th>Capacity</th></tr>
              </thead>
              <tbody>
                {pools.map((p) => (
                  <tr key={`${p.code}-${p.subject}`} className="border-t border-slate-100">
                    <td className="py-1 font-medium">{p.subject} <span className="text-slate-400">{p.code}</span></td>
                    <td>{p.classes}</td>
                    <td>{p.required_periods}</td>
                    <td>{p.eligible_faculty}</td>
                    <td className={p.required_periods > p.faculty_capacity ? 'font-semibold text-red-700' : ''}>{p.faculty_capacity}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Section>
      )}

      {!compact && report.faculty_demand?.length > 0 && (
        <Section title="Faculty demand vs capacity" count={report.faculty_demand.length} defaultOpen={false}>
          <ul className="space-y-1.5">
            {report.faculty_demand.slice(0, 30).map((f) => {
              const pct = f.remaining_capacity ? Math.min(100, Math.round((100 * f.required) / f.remaining_capacity)) : 100;
              return (
                <li key={f.faculty_id} className="text-xs">
                  <div className="flex justify-between gap-2"><span className="truncate font-medium text-slate-700">{f.faculty}</span><span className="shrink-0 text-slate-500">{f.required}/{f.remaining_capacity} periods{f.committed_elsewhere ? ` (+${f.committed_elsewhere} elsewhere)` : ''}</span></div>
                  <div className="mt-0.5 h-1.5 rounded bg-slate-100" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label={`${f.faculty} utilisation`}>
                    <div className={`h-1.5 rounded ${pct >= 100 ? 'bg-red-500' : pct >= 90 ? 'bg-amber-500' : 'bg-emerald-500'}`} style={{ width: `${pct}%` }} />
                  </div>
                </li>
              );
            })}
          </ul>
        </Section>
      )}
    </section>
  );
}

export function ValidationPanel({ validation }) {
  if (!validation) return null;
  const violations = validation.violations || [];
  return (
    <section aria-label="Validation report" data-testid="validation-panel" className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="flex flex-wrap items-center gap-2">
        {validation.valid ? <CheckCircle2 className="text-emerald-600" size={20} aria-hidden="true" /> : <AlertOctagon className="text-red-600" size={20} aria-hidden="true" />}
        <h3 className="font-semibold text-slate-800">{validation.valid ? 'Independently validated — no mandatory violations' : `${validation.errors} blocking violation(s)`}</h3>
        {validation.warnings > 0 && <span className="text-xs text-amber-700">{validation.warnings} warning(s)</span>}
      </div>
      {validation.checked && (
        <p className="mt-1 text-xs text-slate-500">
          Checked {validation.checked.sessions} sessions ({validation.checked.teaching_events} teaching events) across {validation.checked.classes} classes
          {validation.checked.commitments_from?.length ? `, against ${validation.checked.commitments_from.length} other published timetable(s)` : ''}.
        </p>
      )}
      {violations.length > 0 && (
        <ul className="mt-3 max-h-80 space-y-2 overflow-y-auto pr-1">
          {violations.map((v) => (
            <li key={v.id} className="rounded-lg border border-slate-100 p-2.5 text-sm">
              <div className="flex items-start gap-2"><SeverityPill severity={v.severity} /><span className="break-words text-slate-800">{v.explanation}</span></div>
              <div className="mt-1 flex flex-wrap gap-x-3 pl-1 text-xs text-slate-500">
                <span className="font-mono">{v.rule}</span>
                {v.day_time && <span>{v.day_time}</span>}
                {v.affected_class && <span>Class: {v.affected_class}</span>}
              </div>
              {v.recommendation && <p className="mt-1 flex gap-1.5 pl-1 text-xs text-slate-600"><Lightbulb size={13} className="mt-0.5 text-amber-500" aria-hidden="true" />{v.recommendation}</p>}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

const FACTOR_LABELS = {
  faculty_load_balance: 'Faculty workload balance',
  faculty_idle_time: 'Faculty idle time',
  student_idle_time: 'Student idle time',
  subject_distribution: 'Subject distribution',
  consecutive_teaching: 'Consecutive teaching load',
  room_stability: 'Room stability',
  first_last_fairness: 'First/last period fairness',
};

export function QualityCard({ quality }) {
  if (!quality) return null;
  const tone = quality.rating === 'invalid' ? 'text-red-700' : quality.score >= 85 ? 'text-emerald-700' : quality.score >= 70 ? 'text-sky-700' : 'text-amber-700';
  return (
    <section aria-label="Timetable quality" data-testid="quality-card" className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="flex items-baseline gap-3">
        <span className={`text-4xl font-bold tabular-nums ${tone}`}>{quality.score}</span>
        <span className="text-sm text-slate-500">/ 100 · <span className="font-medium capitalize">{quality.rating}</span></span>
      </div>
      <p className="mt-1 text-xs text-slate-500">{quality.explanation}</p>
      {quality.factors?.length > 0 && (
        <ul className="mt-3 space-y-2">
          {quality.factors.map((f) => (
            <li key={f.name} className="text-xs">
              <div className="flex justify-between gap-2"><span className="font-medium text-slate-700">{FACTOR_LABELS[f.name] || f.name}</span><span className="tabular-nums text-slate-500">{Math.round(f.value * 100)}% × {f.weight} → {f.contribution}</span></div>
              <div className="mt-0.5 h-1.5 rounded bg-slate-100"><div className="h-1.5 rounded bg-indigo-500" style={{ width: `${Math.round(f.value * 100)}%` }} /></div>
              <p className="mt-0.5 text-slate-500">{f.detail}</p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function ComparisonPanel({ comparison }) {
  if (!comparison) return null;
  const changes = comparison.changed_sessions || [];
  return (
    <section aria-label="Timetable comparison" data-testid="comparison-panel" className="rounded-2xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
        <span className="font-semibold text-slate-800">{comparison.changed_count} changed session(s)</span>
        <span className="text-slate-500">Stability {Math.round((comparison.stability ?? 0) * 100)}%</span>
        {comparison.quality_before != null && comparison.quality_after != null && (
          <span className="text-slate-500">Quality {comparison.quality_before} → <b>{comparison.quality_after}</b></span>
        )}
      </div>
      {comparison.affected_faculty?.length > 0 && <p className="mt-1 text-xs text-slate-500">Affected faculty: {comparison.affected_faculty.join(', ')}</p>}
      {comparison.affected_classes?.length > 0 && <p className="text-xs text-slate-500">Affected classes: {comparison.affected_classes.join(', ')}</p>}
      {changes.length > 0 && (
        <div className="mt-3 max-h-72 overflow-auto">
          <table className="w-full min-w-[560px] text-left text-xs">
            <thead className="sticky top-0 bg-white text-slate-500"><tr><th className="py-1">Class</th><th>When</th><th>Before</th><th>After</th><th>Why</th></tr></thead>
            <tbody>
              {changes.map((c, i) => (
                <tr key={i} className="border-t border-slate-100 align-top">
                  <td className="py-1 font-medium">{c.class}</td>
                  <td>{c.day} {c.time}</td>
                  <td className="text-red-700">{c.before ? `${c.before.subject || '—'} · ${c.before.faculty || ''}` : '—'}</td>
                  <td className="text-emerald-700">{c.after ? `${c.after.subject || '—'} · ${c.after.faculty || ''}` : '—'}</td>
                  <td className="text-slate-500">{c.reasons?.join(', ')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
