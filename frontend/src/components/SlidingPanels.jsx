import { useEffect, useRef, useState } from 'react';
import { Box } from '@mantine/core';

const EXIT_ANIMATION_MS = 220;

export function usePanelNav() {
  const [panel, setPanel] = useState(null);
  const [, forceRender] = useState(0);

  const lastRef = useRef(null);
  if (panel !== null) lastRef.current = panel;

  useEffect(() => {
    if (panel !== null || lastRef.current === null) return;
    const timeout = setTimeout(() => {
      lastRef.current = null;
      forceRender((n) => n + 1);
    }, EXIT_ANIMATION_MS);
    return () => clearTimeout(timeout);
  }, [panel]);

  return {
    panel,
    displayed: panel ?? lastRef.current,
    isOpen: panel !== null,
    push: setPanel,
    close: () => setPanel(null),
  };
}

export function SlidingPanels({ isOpen, primary, secondary }) {
  return (
    <Box style={{ flex: 1, position: 'relative', overflow: 'hidden', minHeight: 0 }}>
      <Box
        style={{
          position: 'absolute',
          inset: 0,
          transform: isOpen ? 'translateX(-100%)' : 'translateX(0%)',
          transition: 'transform 0.22s ease',
        }}
      >
        {primary}
      </Box>
      <Box
        style={{
          position: 'absolute',
          inset: 0,
          transform: isOpen ? 'translateX(0%)' : 'translateX(100%)',
          transition: 'transform 0.22s ease',
        }}
      >
        {secondary}
      </Box>
    </Box>
  );
}
