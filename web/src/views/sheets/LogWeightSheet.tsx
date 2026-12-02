import { useEffect, useState } from "react";

import { Sheet } from "../../components/Sheet";
import { todayISO } from "../../services/dates";
import { useLogWeight } from "../../services/queries";

interface Props {
  open: boolean;
  onClose: () => void;
}

export function LogWeightSheet({ open, onClose }: Props) {
  const [date, setDate] = useState(todayISO());
  const [kg, setKg] = useState("");
  const [waist, setWaist] = useState("");
  const [time, setTime] = useState("");
  const logWeight = useLogWeight();

  useEffect(() => {
    if (open) {
      setDate(todayISO());
      setKg("");
      setWaist("");
      setTime("");
    }
  }, [open]);

  const save = () => {
    const w = parseFloat(kg);
    if (Number.isNaN(w)) return;
    const body: Parameters<typeof logWeight.mutate>[0] = { date, weight_kg: w };
    if (time) {
      // Convert an explicitly entered Stockholm wall time, independent of browser timezone.
      const wall = Date.parse(`${date}T${time}:00Z`);
      const formatter = new Intl.DateTimeFormat("sv-SE", {
        timeZone: "Europe/Stockholm", year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
      });
      const shown = formatter.format(new Date(wall)).replace(" ", "T");
      const offset = Date.parse(`${shown}Z`) - wall;
      body.measured_at = new Date(wall - offset).toISOString();
    }
    const wa = parseFloat(waist);
    if (!Number.isNaN(wa)) body.waist_cm = wa;
    logWeight.mutate(body, { onSuccess: onClose });
  };

  return (
    <Sheet open={open} onClose={onClose} title="Log weight">
      <label>Date</label>
      <input type="date" value={date} onChange={(e) => setDate(e.target.value)} />
      <label>Measurement time (Stockholm) — optional</label>
      <input type="time" value={time} onChange={(e) => setTime(e.target.value)} />
      <div className="muted">Leave blank if unknown. Only timestamped pre-noon readings enter the morning trend.</div>
      <label>Weight (kg)</label>
      <input
        type="number"
        step="0.1"
        inputMode="decimal"
        autoFocus
        value={kg}
        onChange={(e) => setKg(e.target.value)}
      />
      <label>Waist (cm) — optional</label>
      <input
        type="number"
        step="0.5"
        inputMode="decimal"
        value={waist}
        onChange={(e) => setWaist(e.target.value)}
      />
      <button onClick={save} disabled={logWeight.isPending}>
        {logWeight.isPending ? "Saving…" : "Save"}
      </button>
    </Sheet>
  );
}
