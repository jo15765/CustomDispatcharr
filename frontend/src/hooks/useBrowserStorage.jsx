import { useEffect, useState } from 'react';

const isPlainObject = (value) =>
  value !== null && typeof value === 'object' && !Array.isArray(value);

const getStorage = (storage = 'local') =>
  storage === 'session' ? sessionStorage : localStorage;

export const readStoredJSON = (key, defaultValue, storage = 'local') => {
  try {
    const item = getStorage(storage).getItem(key);
    if (item == null) {
      return defaultValue;
    }

    const parsed = JSON.parse(item);
    if (isPlainObject(defaultValue) && isPlainObject(parsed)) {
      return { ...defaultValue, ...parsed };
    }

    return parsed;
  } catch (error) {
    console.error(`Error reading key "${key}":`, error);
    return defaultValue;
  }
};

export const writeStoredJSON = (key, value, storage = 'local') => {
  try {
    getStorage(storage).setItem(key, JSON.stringify(value));
  } catch (error) {
    console.error(`Error saving setting: ${key}:`, error);
  }
};

const useBrowserStorage = (key, defaultValue, options = {}) => {
  const { storage = 'local' } = options;

  const [value, setValue] = useState(() =>
    readStoredJSON(key, defaultValue, storage)
  );

  useEffect(() => {
    writeStoredJSON(key, value, storage);
  }, [key, value, storage]);

  return [value, setValue];
};

export default useBrowserStorage;
