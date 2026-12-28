/**
 * Drawn illustration of the P4 wearable: wrist band, sensor pod and the parts that matter,
 * labelled in place. Part list from hardware/bom/BOM.csv and the P4 integration document.
 */
export const WEARABLE_PARTS: [string, string][] = [
  ["XIAO ESP32-C3", "Runs signal checks and Model D"],
  ["Optical pulse sensor", "MAX30100, heart rate per window"],
  ["Wrist EDA electrodes", "ADS1115, skin conductance in µS"],
  ["Li-ion battery", "Uncalibrated voltage only"],
  ["Vibration motor", "Commanded by firmware, not verified"],
];

export function WearableIllustration({ className }: { className?: string }) {
  const label = (x: number, y: number, title: string, sub: string, anchor: "start" | "end" = "start") => (
    <g>
      <text x={x} y={y} textAnchor={anchor} fontSize="17" fontWeight="600" fill="var(--ink)">
        {title}
      </text>
      <text x={x} y={y + 21} textAnchor={anchor} fontSize="14" fill="var(--ink-3)">
        {sub}
      </text>
    </g>
  );
  const lead = (x1: number, y1: number, x2: number, y2: number) => (
    <g>
      <path d={`M${x1} ${y1} L${x2} ${y2}`} stroke="var(--ink-3)" strokeWidth="1" fill="none" />
      <circle cx={x1} cy={y1} r="3.5" fill="var(--surface)" stroke="var(--ink)" strokeWidth="1.5" />
    </g>
  );
  return (
    <svg viewBox="0 0 880 432" className={className} role="img" aria-label="Illustration of the AURALIS P4 wearable: a wrist band with a sensor pod containing the pulse sensor, skin-conductance electrodes, ESP32-C3 controller, battery and vibration motor.">
      <defs>
        <linearGradient id="strap" x1="0" x2="0" y1="0" y2="1">
          <stop offset="0" stopColor="var(--ink)" stopOpacity="0.9" />
          <stop offset="1" stopColor="var(--ink)" stopOpacity="0.75" />
        </linearGradient>
        <pattern id="weave" width="8" height="8" patternUnits="userSpaceOnUse">
          <path d="M0 8 L8 0" stroke="var(--paper)" strokeOpacity="0.08" strokeWidth="2" />
        </pattern>
      </defs>

      {/* strap */}
      <rect x="120" y="178" width="640" height="76" rx="38" fill="url(#strap)" />
      <rect x="120" y="178" width="640" height="76" rx="38" fill="url(#weave)" />
      {[180, 214, 248, 282].map((x) => (
        <circle key={x} cx={x} cy="216" r="5" fill="var(--paper)" opacity="0.22" />
      ))}
      <rect x="640" y="190" width="72" height="52" rx="10" fill="none" stroke="var(--paper)" strokeOpacity="0.28" strokeWidth="3" />

      {/* pod */}
      <rect x="330" y="128" width="220" height="176" rx="34" fill="var(--surface)" stroke="var(--ink)" strokeWidth="2.5" />
      <rect x="346" y="144" width="188" height="144" rx="24" fill="var(--surface-2)" />
      {/* controller */}
      <rect x="368" y="160" width="76" height="56" rx="6" fill="var(--ink)" />
      <rect x="380" y="172" width="26" height="22" rx="2" fill="var(--teal)" opacity="0.9" />
      {[0, 1, 2, 3, 4].map((i) => (
        <rect key={i} x={412 + (i % 2) * 14} y={170 + Math.floor(i / 2) * 12} width="9" height="6" rx="1" fill="var(--paper)" opacity="0.35" />
      ))}
      {/* battery */}
      <rect x="456" y="160" width="62" height="56" rx="8" fill="none" stroke="var(--ink)" strokeWidth="2" />
      <rect x="462" y="166" width="38" height="44" rx="4" fill="var(--teal)" opacity="0.35" />
      <rect x="518" y="180" width="5" height="16" rx="1.5" fill="var(--ink)" />
      {/* motor */}
      <circle cx="384" cy="252" r="16" fill="none" stroke="var(--ink)" strokeWidth="2" />
      <circle cx="384" cy="252" r="7" fill="var(--amber)" />
      {/* pulse sensor window */}
      <rect x="420" y="232" width="54" height="40" rx="8" fill="var(--ink)" />
      <circle cx="437" cy="252" r="7" fill="#e5484d" opacity="0.9" />
      <circle cx="458" cy="252" r="5" fill="var(--paper)" opacity="0.5" />
      {/* EDA electrodes */}
      <circle cx="496" cy="244" r="9" fill="none" stroke="var(--ink-2)" strokeWidth="3" />
      <circle cx="496" cy="272" r="9" fill="none" stroke="var(--ink-2)" strokeWidth="3" />

      {/* signal trace leaving the pod */}
      <path d="M550 216 h26 l8 -18 l10 36 l9 -48 l9 30 h20" fill="none" stroke="var(--teal)" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" />

      <g className="max-sm:hidden">
      {/* labels left */}
      {lead(384, 188, 300, 110)}
      <path d="M300 110 H120" stroke="var(--ink-3)" strokeWidth="1" />
      {label(120, 80, "XIAO ESP32-C3", "Runs signal checks and Model D", "start")}
      {lead(384, 252, 300, 322)}
      <path d="M300 322 H120" stroke="var(--ink-3)" strokeWidth="1" />
      {label(120, 340, "Vibration motor", "Commanded by firmware, not verified", "start")}
      {lead(447, 266, 447, 372)}
      {label(447, 392, "Optical pulse sensor", "MAX30100, heart rate per window", "start")}

      {/* labels right */}
      {lead(487, 188, 580, 110)}
      <path d="M580 110 H760" stroke="var(--ink-3)" strokeWidth="1" />
      {label(760, 80, "Li-ion battery", "Uncalibrated voltage only", "end")}
      {lead(505, 272, 600, 322)}
      <path d="M600 322 H760" stroke="var(--ink-3)" strokeWidth="1" />
      {label(760, 340, "Wrist EDA electrodes", "ADS1115, skin conductance in µS", "end")}
      </g>
    </svg>
  );
}
