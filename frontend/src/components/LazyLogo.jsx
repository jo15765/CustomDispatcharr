import React, { useState, useEffect, useRef } from 'react';
import { Skeleton } from '@mantine/core';
import useLogosStore from '../store/logos';
import logo from '../images/logo.png';

const logoRequestQueue = new Set();
let logoRequestTimer = null;

const LazyLogo = ({
  logoId,
  alt = 'logo',
  style = { maxHeight: 18, maxWidth: 55 },
  fallbackSrc = logo,
  ...props
}) => {
  const [isLoading, setIsLoading] = useState(false);
  const [hasError, setHasError] = useState(false);
  const fetchAttempted = useRef(new Set());
  const isMountedRef = useRef(true);

  const logoData = useLogosStore((s) =>
    logoId ? s.logos[logoId] : undefined
  );
  const fetchLogosByIds = useLogosStore((s) => s.fetchLogosByIds);
  const allowLogoRendering = useLogosStore((s) => s.allowLogoRendering);

  const logoSrc = logoData?.cache_url || fallbackSrc;

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  useEffect(() => {

    if (!allowLogoRendering) return;

    if (
      logoId &&
      !logoData &&
      !isLoading &&
      !hasError &&
      !fetchAttempted.current.has(logoId) &&
      isMountedRef.current
    ) {
      setIsLoading(true);
      fetchAttempted.current.add(logoId);
      logoRequestQueue.add(logoId);

      if (logoRequestTimer) {
        clearTimeout(logoRequestTimer);
      }

      logoRequestTimer = setTimeout(async () => {
        if (logoRequestQueue.size > 0) {
          const idsToFetch = Array.from(logoRequestQueue);
          logoRequestQueue.clear();

          try {
            await fetchLogosByIds(idsToFetch);
          } catch (error) {
            console.warn(`Failed to load logos:`, error);

            idsToFetch.forEach((id) => {
              if (fetchAttempted.current.has(id)) {
                fetchAttempted.current.delete(id);
              }
            });
          }
        }

        if (isMountedRef.current) {
          setIsLoading(false);
        }
      }, 100);
    }

    if (logoData && isLoading && isMountedRef.current) {
      setIsLoading(false);
    }

  }, [logoId, fetchLogosByIds, logoData, allowLogoRendering]);

  useEffect(() => {
    if (logoId) {
      setHasError(false);
    }
  }, [logoId]);

  if (logoId && (!allowLogoRendering || !logoData)) {
    return (
      <Skeleton
        height={style.maxHeight || 18}
        width={style.maxWidth || 55}
        style={{ ...style, borderRadius: 4 }}
      />
    );
  }

  return (
    <img
      src={logoSrc}
      alt={alt}
      style={style}
      loading="lazy"
      decoding="async"
      onError={(e) => {
        if (!hasError) {
          setHasError(true);
          e.target.src = fallbackSrc;
        }
      }}
      {...props}
    />
  );
};

export default LazyLogo;
