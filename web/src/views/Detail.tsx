import { Link, useNavigate, useParams } from "react-router-dom";

import { Card } from "../components/Card";
import { SkeletonCard } from "../components/Skeleton";
import { todayISO } from "../services/dates";
import { useDetail } from "../services/queries";

type Row = [string, string] | [string, string, string];

function KVList({ obj, rows }: { obj: object | null | undefined; rows: Row[] }) {
  if (!obj) return <div className="muted">no data</div>;
  const bag = obj as Record<string, unknown>;
  const shown = rows.filter(([k]) => bag[k] !== null && bag[k] !== undefined);
  if (!shown.length) return <div className="muted">no data</div>;
  return (
    <>
      {shown.map(([k, label, suffix = ""]) => (
        <div key={k} className="kv">
          <div className="k">{label}</div>
          <div className="v">
            {String(bag[k])}
            {suffix}
          </div>
        </div>
      ))}
    </>
  );
}

interface ScaleBlob {
  read_at?: string;
  weight_kg?: number | null;
  properties?: Array<{ code?: string; value?: unknown; type?: string; time?: number; dp_id?: number }>;
}

function ScaleCard({ scaleJson }: { scaleJson: string | null | undefined }) {
  if (!scaleJson) return null;
  let s: ScaleBlob;
  try {
    s = JSON.parse(scaleJson);
  } catch {
    return null;
  }
  const props = (s.properties ?? []).filter(
    (p) => p.value !== null && p.value !== undefined && p.value !== 0 && p.value !== "",
  );
  if (!props.length && s.weight_kg === undefined) return null;
  const readTime = s.read_at ? new Date(s.read_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
  return (
    <Card
      title={
        <span>
          Scale <span className="source-badge scale">⚖️ Cleverio {readTime && `· ${readTime}`}</span>
        </span>
      }
    >
      {s.weight_kg !== undefined && s.weight_kg !== null && (
        <div className="kv">
          <div className="k">Weight</div>
          <div className="v">{s.weight_kg} kg</div>
        </div>
      )}
      {props.map((p, i) => (
        <div key={i} className="kv">
          <div className="k">{p.code}</div>
          <div className="v">{String(p.value)}</div>
        </div>
      ))}
    </Card>
  );
}

function fmtDate(iso: string): string {
  const d = new Date(iso + "T12:00");
  return d.toLocaleDateString(undefined, {
    weekday: "long",
    day: "numeric",
    month: "long",
  });
}

function shiftDate(iso: string, days: number): string {
  const d = new Date(iso + "T12:00");
  d.setDate(d.getDate() + days);
  return d.toISOString().slice(0, 10);
}

export function Detail() {
  const { date: dateParam } = useParams<{ date: string }>();
  const nav = useNavigate();
  const date = dateParam ?? todayISO();
  const q = useDetail(date);

  const today = todayISO();
  const prev = shiftDate(date, -1);
  const next = shiftDate(date, 1);
  const isToday = date === today;

  if (q.error) {
    return (
      <>
        <Link className="muted" to="/">← back</Link>
        <h1>{fmtDate(date)}</h1>
        <Card>Error: {(q.error as Error).message}</Card>
      </>
    );
  }

  if (q.isLoading || !q.data) {
    return (
      <>
        <Link className="muted" to="/">← back</Link>
        <h1>{fmtDate(date)}</h1>
        <SkeletonCard />
        <SkeletonCard />
      </>
    );
  }

  const det = q.data;
  const mealTotal = det.meals.reduce((s, m) => s + (m.kcal ?? 0), 0);
  const workoutTotal = det.workouts.reduce((s, w) => s + (w.kcal_burn ?? 0), 0);

  return (
    <>
      <Link className="muted" to="/">← back</Link>
      <div className="detail-header">
        <h1>{fmtDate(date)}</h1>
        <div className="date-nav">
          <button
            type="button"
            className="ghost small"
            onClick={() => nav(`/detail/${prev}`)}
            aria-label="Previous day"
          >
            ← {prev.slice(5)}
          </button>
          {!isToday && (
            <button
              type="button"
              className="ghost small"
              onClick={() => nav(`/detail/${next}`)}
              aria-label="Next day"
            >
              {next.slice(5)} →
            </button>
          )}
        </div>
      </div>

      <Card title="Daily rollup">
        <KVList
          obj={det.daily}
          rows={[
            ["weight_kg", "Weight", " kg"],
            ["waist_cm", "Waist", " cm"],
            ["kcal_in_est", "kcal in"],
            ["kcal_out_est", "kcal out"],
          ]}
        />
      </Card>

      <Card title="Weigh-ins">
        <div className="muted">Morning baseline: {det.morning_weight_kg != null ? `${det.morning_weight_kg} kg` : "none recorded"} · first between 04:00 and 12:00, Stockholm time</div>
        {det.weigh_ins?.map((w) => (
          <div className="kv" key={w.id}>
            <div className="k">{w.measured_at
              ? new Date(w.measured_at).toLocaleTimeString("en-GB", { timeZone: "Europe/Stockholm", hour: "2-digit", minute: "2-digit" })
              : "Time unknown"} · {w.source}</div>
            <div className="v">{w.weight_kg} kg</div>
          </div>
        ))}
      </Card>

      <ScaleCard scaleJson={det.daily?.scale_json as string | null | undefined} />

      {det.oura && (
        <Card
          title={
            <span>
              <span className="source-badge oura">◯ Oura ring</span>
            </span>
          }
        >
          <KVList
            obj={det.oura}
            rows={[
              ["readiness", "Readiness"],
              ["sleep_score", "Sleep score"],
              ["hrv_avg", "HRV balance"],
              ["total_burn", "Total burn", " kcal"],
              ["active_burn", "Active burn", " kcal"],
              ["stress_high_min", "High stress", " min"],
              ["recovery_high_min", "High recovery", " min"],
              ["resilience_level", "Resilience"],
              ["vo2_max", "vO₂ max"],
            ]}
          />
          {det.oura.tags && det.oura.tags.length > 0 && (
            <div className="kv">
              <div className="k">Tags</div>
              <div className="v">
                {det.oura.tags.map((t) => t.name ?? t.type ?? "").join(", ")}
              </div>
            </div>
          )}
        </Card>
      )}

      {det.garmin && (
        <Card
          title={
            <span>
              <span className="source-badge garmin">⌚ Garmin watch</span>
            </span>
          }
        >
          <KVList
            obj={det.garmin}
            rows={[
              ["body_battery", "Body Battery"],
              ["sleep_score", "Sleep score"],
              ["hrv_ms", "HRV", " ms"],
              ["resting_hr", "Resting HR", " bpm"],
              ["stress_avg", "Stress avg"],
              ["steps", "Steps"],
              ["total_burn", "Total burn", " kcal"],
              ["active_burn", "Active burn", " kcal"],
            ]}
          />
        </Card>
      )}

      <Card title={`Meals — ${mealTotal} kcal`}>
        {det.meals.length ? (
          det.meals.map((m) => (
            <div key={m.id} className="meal-row">
              <div>
                <div>
                  <strong>{m.category}</strong> — {m.raw_text ?? ""}
                </div>
                <div className="muted">
                  {m.source === "pending"
                    ? "⏳ estimating…"
                    : `${m.kcal ?? "—"} kcal${m.protein_g ? ` · ${m.protein_g}g P` : ""}${m.food_groups ? ` · ${m.food_groups}` : ""}`}
                </div>
              </div>
            </div>
          ))
        ) : (
          <div className="muted">nothing logged</div>
        )}
      </Card>

      <Card title={`Workouts — ${workoutTotal} kcal`}>
        {det.workouts.length ? (
          det.workouts.map((w) => (
            <div key={w.id} className="meal-row">
              <div>
                <div>
                  <strong>{w.kind}</strong> · {w.duration_min} min
                  {w.kcal_burn ? ` · ${w.kcal_burn} kcal` : ""}
                  {w.avg_hr ? ` · ${w.avg_hr} bpm` : ""}
                </div>
                {w.notes && <div className="muted">{w.notes}</div>}
              </div>
            </div>
          ))
        ) : (
          <div className="muted">none</div>
        )}
      </Card>
    </>
  );
}
