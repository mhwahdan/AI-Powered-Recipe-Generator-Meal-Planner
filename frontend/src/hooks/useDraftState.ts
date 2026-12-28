import { useQueryClient } from "@tanstack/react-query";
import { type Dispatch, type SetStateAction, useEffect, useState } from "react";

import { getDraft, setDraft } from "../api/cache";

/** Like useState, but the value is still there after moving to another page and back (KEEP-01). */
export function useDraftState<T>(name: string, initial: T): [T, Dispatch<SetStateAction<T>>] {
  const queryClient = useQueryClient();
  const [value, setValue] = useState<T>(() => getDraft<T>(queryClient, name) ?? initial);

  useEffect(() => {
    setDraft(queryClient, name, value);
  }, [queryClient, name, value]);

  return [value, setValue];
}
