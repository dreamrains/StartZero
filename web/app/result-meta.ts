import type { Product } from "./api";

type Validation = Record<string, unknown> & { reason?: string };

// Read-only projection of the optional method fields on delivered products.
// Saved reports may omit stats, statistical and column_units.
export type ResultMeta = Omit<Product["meta"], "role"> & {
  role?: string;
  columns?: string[];
  statistical?: boolean;
  stats?: Record<string, unknown> & {
    version?: string;
    limits?: string[];
    prediction?: Validation & { classes?: { label: string | number }[]; confusion?: number[][] };
    baseline?: Validation;
  };
};

export function analysisTable(meta?: ResultMeta, method?: string) {
  return meta?.statistical || meta?.role === "coefficients" || meta?.role === "sample_sizes" ||
    /^(compare|design|estimate|regression|model|cluster|segment|project|curve|time|plan)\./.test(method ?? "");
}
