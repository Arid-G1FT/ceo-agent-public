import type { Project } from './api';

type NamedProject = Pick<Project, 'project_id' | 'title'>;

function optionText(text: string) {
  // Native option text collapses ASCII whitespace, including at both ends.
  return text.replace(/[\t\n\f\r ]+/g, ' ').replace(/^ | $/g, '');
}

export function projectLabels(projects: readonly NamedProject[]) {
  const projectsByTitle = new Map<string, NamedProject[]>();
  for (const project of projects) {
    const titleKey = optionText(project.title);
    const group = projectsByTitle.get(titleKey);
    if (group) group.push(project);
    else projectsByTitle.set(titleKey, [project]);
  }

  const used = new Set(projectsByTitle.keys());
  const labels = new Map<string, string>();
  for (const group of projectsByTitle.values()) {
    if (group.length === 1) {
      const [project] = group;
      labels.set(project.project_id, project.title);
      continue;
    }
    let ordinal = 0;
    // Keep each label attached to the same project when the list order changes.
    group.sort((a, b) => a.project_id < b.project_id ? -1 : a.project_id > b.project_id ? 1 : 0);
    for (const { project_id, title } of group) {
      let label: string;
      let labelKey: string;
      do {
        ordinal += 1;
        label = ordinal + ' · ' + title;
        labelKey = optionText(label);
      } while (used.has(labelKey));
      labels.set(project_id, label);
      used.add(labelKey);
    }
  }
  return labels;
}
