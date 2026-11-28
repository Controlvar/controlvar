// panel-imports.test.tsx's positive control: a file that imports the
// dashboard's API client, as a panel file must not.
import { apiFetch } from "@/services/api";

export const client = apiFetch;
