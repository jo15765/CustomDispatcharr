import React, { useLayoutEffect, useRef, useState } from 'react';
import { Box, Group } from '@mantine/core';
import { useElementSize } from '@mantine/hooks';

const EvenlyWrappedPills = ({ items, gap = 'xs', justify = 'center' }) => {
  const { ref: containerRef, width } = useElementSize();
  const measureRefs = useRef([]);
  const [rowCount, setRowCount] = useState(1);

  useLayoutEffect(() => {
    const tops = measureRefs.current
      .slice(0, items.length)
      .map((el) => el?.offsetTop ?? 0);
    const uniqueTops = new Set(tops);
    setRowCount(Math.max(1, uniqueTops.size));

  }, [items.length, width]);

  const perRow = Math.max(1, Math.ceil(items.length / rowCount));
  const rows = [];
  for (let i = 0; i < items.length; i += perRow) {
    rows.push(items.slice(i, i + perRow));
  }

  return (
    <Box ref={containerRef} style={{ width: '100%' }}>
      {}
      <Group
        gap={gap}
        wrap="wrap"
        style={{ position: 'absolute', visibility: 'hidden', pointerEvents: 'none', width: width || undefined }}
        aria-hidden="true"
      >
        {items.map((item, i) => (
          <span key={item.key} ref={(el) => (measureRefs.current[i] = el)}>
            {item.node}
          </span>
        ))}
      </Group>

      {rows.map((row, i) => (
        <Group key={i} gap={gap} wrap="nowrap" justify={justify} mt={i > 0 ? gap : 0}>
          {row.map((item) => item.node)}
        </Group>
      ))}
    </Box>
  );
};

export default EvenlyWrappedPills;
