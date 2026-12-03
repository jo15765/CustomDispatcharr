import { useState, useEffect, useCallback, useMemo } from 'react';
import useLogosStore from '../store/logos';

export const useLogoSelection = () => {
  const [isLoading, setIsLoading] = useState(false);
  const [isInitialized, setIsInitialized] = useState(false);

  const logos = useLogosStore((s) => s.logos);
  const fetchLogos = useLogosStore((s) => s.fetchLogos);
  const hasEnoughLogos = Object.keys(logos).length > 0;

  const ensureLogosLoaded = useCallback(async () => {
    if (isLoading || (hasEnoughLogos && isInitialized)) {
      return;
    }

    setIsLoading(true);
    try {
      await fetchLogos();
      setIsInitialized(true);
    } catch (error) {
      console.error('Failed to load logos for selection:', error);
    } finally {
      setIsLoading(false);
    }
  }, [isLoading, hasEnoughLogos, isInitialized, fetchLogos]);

  return {
    logos,
    isLoading,
    ensureLogosLoaded,
    hasLogos: hasEnoughLogos,
  };
};

export const useChannelLogoSelection = () => {
  const [isInitialized, setIsInitialized] = useState(false);
  const channelLogos = useLogosStore((s) => s.channelLogos);
  const hasLoadedChannelLogos = useLogosStore((s) => s.hasLoadedChannelLogos);
  const backgroundLoading = useLogosStore((s) => s.backgroundLoading);
  const fetchChannelAssignableLogos = useLogosStore(
    (s) => s.fetchChannelAssignableLogos
  );

  const hasLogos = Object.keys(channelLogos).length > 0;

  const ensureLogosLoaded = useCallback(async () => {
    if (backgroundLoading) {
      return;
    }

    if ((hasLoadedChannelLogos && hasLogos) || isInitialized) {
      return;
    }

    try {
      await fetchChannelAssignableLogos();
      setIsInitialized(true);
    } catch (error) {
      console.error('Failed to load channel logos:', error);
    }
  }, [
    backgroundLoading,
    hasLoadedChannelLogos,
    hasLogos,
    fetchChannelAssignableLogos,
    isInitialized,
  ]);

  return {
    logos: channelLogos,
    isLoading: backgroundLoading,
    ensureLogosLoaded,
    hasLogos,
  };
};

export const useLogosById = (logoIds = []) => {
  const [isLoading, setIsLoading] = useState(false);
  const [loadedIds, setLoadedIds] = useState(new Set());

  const logos = useLogosStore((s) => s.logos);
  const fetchLogosByIds = useLogosStore((s) => s.fetchLogosByIds);

  const missingIds = useMemo(() => {
    return logoIds.filter((id) => id && !logos[id] && !loadedIds.has(id));
  }, [logoIds, logos, loadedIds]);

  const logoIdsString = logoIds.join(',');

  useEffect(() => {
    if (missingIds.length > 0 && !isLoading) {
      setIsLoading(true);

      setLoadedIds((prev) => new Set([...prev, ...missingIds]));

      fetchLogosByIds(missingIds)
        .then(() => setIsLoading(false))
        .catch((error) => {
          console.error('Failed to load logos by IDs:', error);

          setLoadedIds((prev) => {
            const newSet = new Set(prev);
            missingIds.forEach((id) => newSet.delete(id));
            return newSet;
          });
          setIsLoading(false);
        });
    }
  }, [logoIdsString, missingIds, isLoading, fetchLogosByIds]);

  return {
    logos,
    isLoading,
    missingLogos: missingIds.length,
  };
};
