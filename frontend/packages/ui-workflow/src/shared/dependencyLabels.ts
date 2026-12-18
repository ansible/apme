const inclusions = {
  specified: {
    label: 'Declared',
    description: 'Declared in a requirements file',
  },
  learned: {
    label: 'Detected',
    description: 'Detected from references in the playbook',
  },
  dependency: {
    label: 'Dependency',
    description: 'Installed as a dependency',
  },
} as const;

export function collectionInclusion(source: string) {
  return Object.prototype.hasOwnProperty.call(inclusions, source)
    ? inclusions[source as keyof typeof inclusions]
    : undefined;
}

export function collectionRepositoryLabel(repository?: string): string {
  const name = repository?.trim();
  switch (name?.toLowerCase()) {
    case 'certified':
      return 'Certified';
    case 'validated':
      return 'Validated';
    case 'community':
      return 'Community';
    case 'git':
      return 'Git';
    default:
      return name || 'Unknown';
  }
}
