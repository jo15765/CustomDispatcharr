import React, { useEffect, useMemo, useState } from 'react';
import {
  Accordion,
  AccordionControl,
  AccordionItem,
  AccordionPanel,
  Box,
  Paper,
  SimpleGrid,
  Stack,
  Tabs,
} from '@mantine/core';
import { Field } from './Field.jsx';

const ruleMatches = (fields, settings, rule) => {
  if (!rule || typeof rule !== 'object' || Array.isArray(rule)) return true;
  return Object.entries(rule).every(([id, expected]) => {
    const raw = settings?.[id];
    const source = fields.find((field) => field.id === id);
    const actual =
      raw === undefined || raw === null || raw === '' ? source?.default : raw;
    return String(actual ?? '') === String(expected);
  });
};

const spansRow = (field) =>
  field.type === 'text' || field.type === 'table' || field.type === 'file' || field.type === 'info';

const PluginFieldList = ({
  plugin,
  settings,
  updateField,
  expandAll = false,
  presentation = 'accordion',
  toolbar = null,
}) => {
  const fields = useMemo(() => plugin.fields || [], [plugin.fields]);

  const visibleFields = useMemo(() => {
    const sections = new Map(
      fields
        .filter((field) => field.type === 'section')
        .map((field) => [field.id, field])
    );
    return fields.filter((field) => {
      if (!ruleMatches(fields, settings, field.visible_when)) return false;
      const section = field.section ? sections.get(field.section) : null;
      return !section || ruleMatches(fields, settings, section.visible_when);
    });
  }, [fields, settings]);

  const sectionMarkers = useMemo(
    () => visibleFields.filter((field) => field.type === 'section'),
    [visibleFields]
  );
  const sectionIds = useMemo(
    () => new Set(sectionMarkers.map((section) => section.id)),
    [sectionMarkers]
  );

  const startsOpen = (section) => expandAll || !section.collapsed;

  const [openSections, setOpenSections] = useState(() =>
    sectionMarkers.filter(startsOpen).map((section) => section.id)
  );

  useEffect(() => {
    setOpenSections((current) => {
      const ids = sectionMarkers.map((section) => section.id);
      const kept = current.filter((id) => ids.includes(id));
      const opened = sectionMarkers
        .filter((section) => startsOpen(section) && !kept.includes(section.id))
        .map((section) => section.id);
      const next = [...kept, ...opened];
      if (
        next.length === current.length &&
        next.every((id, index) => id === current[index])
      ) {
        return current;
      }
      return next;
    });
  }, [sectionMarkers]);

  const ungroupedFields = visibleFields.filter(
    (field) =>
      field.type !== 'section' &&
      (!field.section || !sectionIds.has(field.section))
  );
  const firstSectionIndex = visibleFields.findIndex((field) => field.type === 'section');
  const leadingFields = firstSectionIndex === -1
    ? ungroupedFields
    : ungroupedFields.filter((field) => visibleFields.indexOf(field) < firstSectionIndex);
  const trailingFields = firstSectionIndex === -1
    ? []
    : ungroupedFields.filter((field) => visibleFields.indexOf(field) > firstSectionIndex);

  const [activeSection, setActiveSection] = useState(sectionMarkers[0]?.id || '');
  useEffect(() => {
    if (!sectionMarkers.some((section) => section.id === activeSection)) {
      setActiveSection(sectionMarkers[0]?.id || '');
    }
  }, [sectionMarkers, activeSection]);

  const renderField = (field) => (
    <Field
      key={field.id}
      field={field}
      value={settings?.[field.id]}
      onChange={updateField}
      pluginKey={plugin.key}
    />
  );

  if (presentation === 'tabs' && sectionMarkers.length > 0) {
    const active = sectionMarkers.find((section) => section.id === activeSection) || sectionMarkers[0];
    const members = visibleFields.filter((field) => field.section === active.id);
    return (
      <Stack gap="md">
        {leadingFields.map(renderField)}
        {toolbar}
        <Tabs value={active.id} onChange={setActiveSection}>
          <Tabs.List>
            {sectionMarkers.map((section) => (
              <Tabs.Tab key={section.id} value={section.id}>
                {section.label || section.id}
              </Tabs.Tab>
            ))}
          </Tabs.List>
        </Tabs>
        <Paper withBorder p="md" radius="md">
          <SimpleGrid cols={{ base: 1, lg: 2 }} spacing="lg">
            {members.map((field) => (
              <Box key={field.id} style={spansRow(field) ? { gridColumn: '1 / -1' } : undefined}>
                {renderField(field)}
              </Box>
            ))}
          </SimpleGrid>
        </Paper>
        {trailingFields.map(renderField)}
      </Stack>
    );
  }

  return (
    <Stack gap="md">
      {ungroupedFields.map(renderField)}
      {toolbar}
      {sectionMarkers.length > 0 && (
        <Accordion
          multiple
          variant="separated"
          value={openSections}
          onChange={setOpenSections}
        >
          {sectionMarkers.map((section) => {
            const members = visibleFields.filter((field) => field.section === section.id);
            return (
              <AccordionItem key={section.id} value={section.id}>
                <AccordionControl>{section.label || section.id}</AccordionControl>
                <AccordionPanel>
                  <Stack gap="md">{members.map(renderField)}</Stack>
                </AccordionPanel>
              </AccordionItem>
            );
          })}
        </Accordion>
      )}
    </Stack>
  );
};

export default PluginFieldList;
