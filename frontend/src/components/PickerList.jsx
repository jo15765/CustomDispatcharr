import { List } from 'react-window';

function PickerRow({ index, style, ariaAttributes, items, render }) {
  const item = items[index];
  if (!item) return null;
  return (
    <div style={style} {...ariaAttributes}>
      {render(item, index)}
    </div>
  );
}

export function PickerList({
  height = 200,
  width,
  itemSize,
  items,
  listRef,
  children,
}) {
  return (
    <List
      style={{ height, width: width ?? '100%' }}
      rowCount={items.length}
      rowHeight={itemSize}
      rowComponent={PickerRow}
      rowProps={{ items, render: children }}
      listRef={listRef}
      overscanCount={4}
    />
  );
}
