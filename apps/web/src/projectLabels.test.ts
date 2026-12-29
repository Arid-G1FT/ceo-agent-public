// @vitest-environment jsdom
import { expect, it } from 'vitest';
import { projectLabels } from './projectLabels';

it('keeps each project label stable across roster reordering and preserves registered titles', () => {
  const longTitle = '周末放映'.repeat(35);
  const projects = [
    { project_id: 'room-b', title: longTitle },
    { project_id: 'reserved-prefix', title: '1 · ' + longTitle },
    { project_id: 'reserved-suffix', title: longTitle + '（第 1 项）' },
    { project_id: 'solo', title: '导览服务' },
    { project_id: 'room-a', title: longTitle },
  ];
  const labels = projectLabels(projects);

  expect(labels).toEqual(new Map([
    ['room-a', '2 · ' + longTitle],
    ['room-b', '3 · ' + longTitle],
    ['reserved-prefix', '1 · ' + longTitle],
    ['reserved-suffix', longTitle + '（第 1 项）'],
    ['solo', '导览服务'],
  ]));
  expect(projectLabels([...projects].reverse())).toEqual(labels);
  expect(projects[0]).toEqual({ project_id: 'room-b', title: longTitle });
  expect(projectLabels([]).size).toBe(0);
});

function nativeOptionLabel(text: string) {
  const option = document.createElement('option');
  option.textContent = text;
  return option.label;
}

it('reserves registered labels as a native project picker displays collapsed whitespace', () => {
  const title = '夜间开放'.repeat(35);
  const reservedOne = ' 1  · ' + title + ' ';
  const reservedTwo = '2\t·\n' + title;
  const projects = [
    { project_id: 'room-b', title },
    { project_id: 'registered-1', title: reservedOne },
    { project_id: 'registered-2', title: reservedTwo },
    { project_id: 'room-a', title },
  ].map(project => Object.freeze(project));
  const labels = projectLabels(projects);
  const visible = projects.map(project => nativeOptionLabel(labels.get(project.project_id) ?? ''));

  expect(visible).toEqual(['4 · ' + title, '1 · ' + title, '2 · ' + title, '3 · ' + title]);
  expect(visible.map(label => label.slice(0, 4))).toEqual(['4 · ', '1 · ', '2 · ', '3 · ']);
  expect(projectLabels([...projects].reverse())).toEqual(labels);
  expect(labels.get('registered-1')).toBe(reservedOne);
  expect(labels.get('registered-2')).toBe(reservedTwo);
  expect(projects.map(row => row.title)).toEqual([title, reservedOne, reservedTwo, title]);
});

it('distinguishes registered project names that are already equal when displayed', () => {
  const projects = [
    { project_id: 'room-b', title: '夜间 \f 开放' },
    { project_id: 'unbroken', title: '夜间\u00a0开放' },
    { project_id: 'room-a', title: '夜间 \r\n开放' },
  ];
  const labels = projectLabels(projects);

  expect(nativeOptionLabel(labels.get('room-a') ?? '')).toBe('1 · 夜间 开放');
  expect(nativeOptionLabel(labels.get('room-b') ?? '')).toBe('2 · 夜间 开放');
  expect(labels.get('unbroken')).toBe('夜间\u00a0开放');
  expect(projectLabels([...projects].reverse())).toEqual(labels);
});
