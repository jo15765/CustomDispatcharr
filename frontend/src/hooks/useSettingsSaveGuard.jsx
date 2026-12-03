import { useCallback, useRef } from 'react';

export default function useSettingsSaveGuard() {
  const isSavingRef = useRef(false);

  const runSave = useCallback(async (fn) => {
    isSavingRef.current = true;
    try {
      return await fn();
    } finally {
      isSavingRef.current = false;
    }
  }, []);

  return { isSavingRef, runSave };
}
