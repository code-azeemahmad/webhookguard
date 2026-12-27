import Link from "next/link";

import { type Period, PERIODS } from "@/lib/overview";

const PERIOD_NAMES: Record<Period, string> = {
  "24h": "Last 24 hours",
  "7d": "Last 7 days",
  "30d": "Last 30 days",
};

export function periodFrom(text: string | null): Period {
  return PERIODS.find((period) => period === text) ?? "24h";
}

export function PeriodLinks({ chosen, hrefOf }: { chosen: Period; hrefOf: (p: Period) => string }) {
  return (
    <nav aria-label="Period" className="flex flex-wrap gap-1">
      {PERIODS.map((period) => (
        <Link
          key={period}
          href={hrefOf(period)}
          aria-current={period === chosen ? "true" : undefined}
          className="rounded px-3 py-2 text-sm hover:bg-paper aria-[current=true]:bg-paper aria-[current=true]:font-semibold"
        >
          {PERIOD_NAMES[period]}
        </Link>
      ))}
    </nav>
  );
}
