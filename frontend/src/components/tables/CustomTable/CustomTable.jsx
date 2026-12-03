import { Box } from '@mantine/core';
import CustomTableHeader from './CustomTableHeader';
import { useMemo } from 'react';
import CustomTableBody from './CustomTableBody';

const CustomTable = ({ table }) => {
  const tableSize = table?.tableSize ?? 'default';

  const columnSizing = table.getState().columnSizing;

  const minTableWidth = useMemo(() => {
    void columnSizing;
    const headerGroups = table.getHeaderGroups();
    if (!headerGroups || headerGroups.length === 0) return 0;

    return (
      headerGroups[0]?.headers.reduce((total, header) => {
        const colDef = header.column.columnDef;
        const size = colDef.grow
          ? colDef.resizeMinSize ?? colDef.minSize ?? 0
          : header.getSize();
        return total + size;
      }, 0) || 0
    );
  }, [table, columnSizing]);

  const columnSizeVars = useMemo(() => {
    void columnSizing;
    return table.getFlatHeaders().reduce((vars, header) => {
      if (!header.column.columnDef.grow || header.column.columnDef.flexRatio) {
        vars[`--header-${header.id}-size`] = `${header.getSize()}px`;
        if (header.column.columnDef.flexRatio) {
          vars[`--header-${header.id}-ratio`] = header.getSize();
        }
      }
      return vars;
    }, {});
  }, [table, columnSizing]);

  return (
    <Box
      className={`divTable table-striped table-size-${tableSize}`}
      data-table-id={table.tableId}
      style={{
        width: '100%',
        maxWidth: '100%',
        minWidth: `${minTableWidth}px`,
        height: table.fillHeight ? '100%' : undefined,
        minHeight: 0,
        display: 'flex',
        flexDirection: 'column',
        overflowY: table.fillHeight ? 'auto' : undefined,
        ...columnSizeVars,
      }}
    >
      <CustomTableHeader
        filters={table.filters}
        getHeaderGroups={table.getHeaderGroups}
        allRowIds={table.allRowIds}
        headerCellRenderFns={table.headerCellRenderFns}
        onSelectAllChange={
          table.onSelectAllChange ? table.onSelectAllChange : null
        }
        selectedTableIds={table.selectedTableIds}
        headerPinned={table.headerPinned}
        enableDragDrop={table.enableDragDrop}
        onResetColumnSizing={table.onResetColumnSizing}
        onColumnResizePreview={table.onColumnResizePreview}
      />
      <CustomTableBody
        getRowModel={table.getRowModel}
        bodyCellRenderFns={table.bodyCellRenderFns}
        expandedRowIds={table.expandedRowIds}
        expandedRowRenderer={table.expandedRowRenderer}
        renderBodyCell={table.renderBodyCell}
        getRowStyles={table.getRowStyles}
        tableCellProps={table.tableCellProps}
        enableDragDrop={table.enableDragDrop}
        selectedTableIdsSet={table.selectedTableIdsSet}
        handleRowClickRef={table.handleRowClickRef}
        tableSize={table.tableSize}
      />
    </Box>
  );
};

export default CustomTable;
