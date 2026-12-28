import { createContext } from "react";
import type { CohortStore } from "./store";

export const CohortContext = createContext<CohortStore | null>(null);
