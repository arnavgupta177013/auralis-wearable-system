import { useNow, useStream } from "../../state/context";
import { KeyValues, Mono, Notice, PageHeader, Panel, PanelHeader, Pill, cx } from "../../components/ui";
import { age } from "../../lib/format";

// software/ml-models/wesad_edge_model/README.md, "Results (LOSO, 15 held-out subjects, 30 s windows, 5 s step)".
const RESULTS = [
  { model: "R, research reference (not deployed)", op: "OP1", f1: "0.841 ± 0.132", sens: "0.927", spec: "0.820", prec: "0.802", prauc: "0.948", fa: "16.9", worst: "S13, 0.574", f1v: 0.841 },
  { model: "D, deployment candidate", op: "OP1", f1: "0.779 ± 0.217", sens: "0.799", spec: "0.892", prec: "0.846", prauc: "0.951", fa: "18.7", worst: "S2, 0.140", f1v: 0.779 },
  { model: "D shipped (default)", op: "OP1 + 4-of-5 smoothing", f1: "0.762 ± 0.244", sens: "0.745", spec: "0.929", prec: "0.895", prauc: "0.951", fa: "7.6", worst: "S2, 0.033", f1v: 0.762, shipped: true },
];

const STATUS: { item: string; level: 0 | 1 | 2 | 3 | 4 }[] = [
  { item: "Model D on WESAD (leave-one-subject-out)", level: 2 },
  { item: "JSON, scikit-learn and C header agreement", level: 2 },
  { item: "C streaming front end vs Python reference (15 WESAD subjects)", level: 2 },
  { item: "Embedded signal-quality and inference-safety pipeline", level: 2 },
  { item: "Firmware 0.6.0 build for XIAO ESP32-C3 (P4)", level: 1 },
  { item: "Bench part identification and I²C bus", level: 3 },
  { item: "BLE protocol 1.2 and reference client", level: 2 },
  { item: "Gateway health endpoints", level: 2 },
  { item: "Application REST and realtime API", level: 0 },
  { item: "Backend simulator", level: 0 },
  { item: "Physical validation against reference instruments", level: 0 },
];
const LEVELS = ["Planned", "Implemented, not run", "Host-verified", "Observed on hardware", "Physically validated"];

export function Research() {
  const now = useNow();
  const counters = useStream((s) => s.counters);
  const rejected = useStream((s) => s.rejectedLog);
  const gaps = useStream((s) => s.gaps);

  return (
    <div>
      <PageHeader
        title="Research and evidence"
        lede="Where the model came from, how it was evaluated, and what has and has not been verified. Laboratory results on the WESAD dataset are kept separate from results on the AURALIS device, of which there are none yet."
      />

      <Notice tone="amber" title="Nothing in AURALIS is physically validated today">
        WESAD results describe a laboratory stressor (TSST) measured with an Empatica E4, not this wearable. They are not evidence of how the P4 prototype performs on a person.
      </Notice>

      <div className="mt-5 grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.5fr)]">
        <Panel aria-labelledby="md">
          <PanelHeader id="md" title="Model D" sub="Frozen deployment model" aside={<Pill tone="quiet" icon={false}>D/stepc-1/f52d357a</Pill>} />
          <div className="px-5 pb-5">
            <p className="text-[14px] leading-6 text-ink-2">A three-input logistic regression that classifies each 30 s window as resembling the WESAD stressor condition or not. It runs on the wearable; this app never recomputes it.</p>
            <ol className="mt-4 space-y-2 text-[13.5px]">
              {[
                ["Mean heart rate", "bpm over the window, from the optical sensor"],
                ["Relative EDA slope", "slope of low-passed EDA divided by your calibration variability"],
                ["Relative SCR count", "skin-conductance peaks above your calibrated prominence"],
              ].map(([k, d], i) => (
                <li key={k} className="flex gap-3">
                  <span className="grid size-6 shrink-0 place-items-center rounded-full bg-surface-2 text-[12px] font-semibold text-ink tabular">{i + 1}</span>
                  <span>
                    <span className="font-medium text-ink">{k}</span>
                    <span className="block text-ink-3">{d}</span>
                  </span>
                </li>
              ))}
            </ol>
            <KeyValues
              className="mt-4"
              rows={[
                ["Window and stride", "30 s, every 5 s"],
                ["Operating point", "OP1, logit threshold 0.0644"],
                ["Smoothing", "Pattern if 4 of the last 5 windows are positive"],
                ["Score", "Uncalibrated logit; not a probability"],
                ["Calibration", "5 min seated rest on the wearable"],
                ["Parameters", "7 floating-point values"],
              ]}
            />
          </div>
        </Panel>

        <Panel aria-labelledby="loso">
          <PanelHeader id="loso" title="Laboratory results on WESAD" sub="Leave-one-subject-out over 15 subjects; mean ± SD across subjects. Host-evaluated, not on the device." aside={<Pill tone="quiet" icon={false}>Dataset: WESAD</Pill>} />
          <div className="scrollbar-thin overflow-x-auto px-5" tabIndex={0} role="region" aria-label="WESAD results table, scrolls sideways">
            <table className="w-full min-w-[640px] text-left text-[13px] tabular">
              <caption className="sr-only">Leave-one-subject-out results for three model configurations</caption>
              <thead className="text-[12px] text-ink-3">
                <tr className="border-b border-line">
                  {["Configuration", "F1", "Sensitivity", "Specificity", "Precision", "PR-AUC", "False-alarm events per hour", "Worst subject (F1)"].map((h) => (
                    <th key={h} scope="col" className="py-2 pr-3 font-medium">
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {RESULTS.map((r) => (
                  <tr key={r.model} className={cx("border-b border-line last:border-0", r.shipped && "bg-teal-soft/50")}>
                    <th scope="row" className="py-2.5 pr-3 font-medium text-ink">
                      {r.model}
                      <span className="block text-[12px] font-normal text-ink-3">{r.op}</span>
                    </th>
                    <td className="py-2.5 pr-3">
                      <div className="text-ink">{r.f1}</div>
                      <div className="mt-1 h-1 w-20 rounded-full bg-surface-2">
                        <div className="h-full rounded-full bg-teal" style={{ width: `${r.f1v * 100}%` }} />
                      </div>
                    </td>
                    <td className="py-2.5 pr-3">{r.sens}</td>
                    <td className="py-2.5 pr-3">{r.spec}</td>
                    <td className="py-2.5 pr-3">{r.prec}</td>
                    <td className="py-2.5 pr-3">{r.prauc}</td>
                    <td className="py-2.5 pr-3">{r.fa}</td>
                    <td className="py-2.5 pr-3">{r.worst}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <ul className="mt-2 list-disc space-y-1.5 px-5 pb-5 pl-10 text-[13px] leading-5 text-ink-2">
            <li>These figures are optimistic: the configuration was chosen after seeing held-out results from 192 candidates. The deployed model is fitted on all 15 subjects and has no held-out estimate of its own.</li>
            <li>Subjects S2 and S3 are poorly detected (shipped F1 0.033 and 0.446, mostly missed stress).</li>
            <li>On WESAD, time since session start alone predicts the stress condition well (LOSO F1 0.94 to 0.95), so the protocol's timing cannot be fully separated from physiology.</li>
            <li>Median alert latency after stressor onset: 44.1 s for the shipped configuration; worst case 196 s.</li>
          </ul>
        </Panel>
      </div>

      <div className="mt-5 grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-2">
        <Panel aria-labelledby="dev-res">
          <PanelHeader id="dev-res" title="Results on the AURALIS device" aside={<Pill tone="quiet" icon={false}>Dataset: none</Pill>} />
          <div className="px-5 pb-5">
            <p className="text-[14px] leading-6 text-ink-2">No device results exist yet. Human-participant measurement waits for institutional ethics approval and the relevant safety prerequisites. When device results exist they will be reported here, separately from WESAD.</p>
            <h3 className="mt-5 mb-2 text-[13px] font-semibold text-ink">Implementation status, as of 6 Dec 2026</h3>
            <ul className="divide-y divide-line text-[13px]">
              {STATUS.map((s) => (
                <li key={s.item} className="flex items-center justify-between gap-4 py-2">
                  <span className="text-ink-2">{s.item}</span>
                  <span className="flex shrink-0 items-center gap-2">
                    <span className="flex gap-0.5" aria-hidden>
                      {[0, 1, 2, 3, 4].map((i) => (
                        <span key={i} className={cx("h-2.5 w-1.5 rounded-[1px]", i <= s.level && s.level > 0 ? "bg-teal" : i === 0 && s.level === 0 ? "bg-quiet/50" : "bg-surface-2")} />
                      ))}
                    </span>
                    <span className="w-36 text-right text-ink-3">{LEVELS[s.level]}</span>
                  </span>
                </li>
              ))}
            </ul>
          </div>
        </Panel>

        <Panel aria-labelledby="tm">
          <PanelHeader id="tm" title="Stream integrity, this browser session" sub="Counted by this app as it validates incoming messages. Simulator stream, not device measurements." />
          <div className="px-5 pb-5">
            <KeyValues
              rows={[
                ["Records accepted", counters.accepted.toLocaleString()],
                ["Duplicates dropped", counters.duplicates.toLocaleString()],
                ["Late records placed in order", counters.reordered.toLocaleString()],
                ["Messages rejected by validation", counters.rejected.toLocaleString()],
                ["Records for other devices refused", counters.foreign.toLocaleString()],
                ["Gaps reported by the gateway", gaps.length.toLocaleString()],
                ["Device reboots seen", counters.bootChanges.toLocaleString()],
              ]}
            />
            <h3 className="mt-5 mb-2 text-[13px] font-semibold text-ink">Most recent rejections</h3>
            {rejected.length === 0 ? (
              <p className="text-[13px] text-ink-3">None. Choose the “Malformed messages” scenario to see validation at work.</p>
            ) : (
              <ul className="space-y-1.5 text-[12.5px]">
                {rejected.slice(0, 8).map((r, i) => (
                  <li key={i} className="flex gap-3">
                    <span className="w-16 shrink-0 text-ink-3 tabular">{age(new Date(r.at).toISOString(), now)}</span>
                    {/* Rendered as text only; payload content is never interpreted as markup. */}
                    <Mono>{r.reason}</Mono>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </Panel>
      </div>
    </div>
  );
}
