import { useState, useEffect, useCallback } from 'react';

const useTablePreferences = () => {

  const [headerPinned, setHeaderPinnedState] = useState(() => {
    try {
      const prefs = localStorage.getItem('table-preferences');
      if (prefs) {
        const parsed = JSON.parse(prefs);
        return parsed.headerPinned ?? false;
      }
    } catch (e) {
      console.error('Error reading headerPinned from localStorage:', e);
    }
    return false;
  });

  const [tableSize, setTableSizeState] = useState(() => {
    try {

      const prefs = localStorage.getItem('table-preferences');
      if (prefs) {
        const parsed = JSON.parse(prefs);
        if (parsed.tableSize) {
          return parsed.tableSize;
        }
      }

      const oldSize = localStorage.getItem('table-size');
      if (oldSize) {
        return JSON.parse(oldSize);
      }
    } catch (e) {
      console.error('Error reading tableSize from localStorage:', e);
    }
    return 'default';
  });

  useEffect(() => {
    const handleCustomEvent = (e) => {
      if (
        e.detail.headerPinned !== undefined &&
        e.detail.headerPinned !== headerPinned
      ) {
        setHeaderPinnedState(e.detail.headerPinned);
      }
      if (
        e.detail.tableSize !== undefined &&
        e.detail.tableSize !== tableSize
      ) {
        setTableSizeState(e.detail.tableSize);
      }
    };

    window.addEventListener('table-preferences-changed', handleCustomEvent);
    return () =>
      window.removeEventListener(
        'table-preferences-changed',
        handleCustomEvent
      );
  }, [headerPinned, tableSize]);

  const setHeaderPinned = useCallback((value) => {
    setHeaderPinnedState(value);

    try {

      let prefs = {};
      const stored = localStorage.getItem('table-preferences');
      if (stored) {
        prefs = JSON.parse(stored);
      }
      prefs.headerPinned = value;
      localStorage.setItem('table-preferences', JSON.stringify(prefs));

      window.dispatchEvent(
        new CustomEvent('table-preferences-changed', {
          detail: { headerPinned: value },
        })
      );
    } catch (e) {
      console.error('Error saving headerPinned to localStorage:', e);
    }
  }, []);

  const setTableSize = useCallback((value) => {
    setTableSizeState(value);

    try {

      let prefs = {};
      const stored = localStorage.getItem('table-preferences');
      if (stored) {
        prefs = JSON.parse(stored);
      }
      prefs.tableSize = value;
      localStorage.setItem('table-preferences', JSON.stringify(prefs));

      window.dispatchEvent(
        new CustomEvent('table-preferences-changed', {
          detail: { tableSize: value },
        })
      );
    } catch (e) {
      console.error('Error saving tableSize to localStorage:', e);
    }
  }, []);

  return { headerPinned, setHeaderPinned, tableSize, setTableSize };
};

export default useTablePreferences;
