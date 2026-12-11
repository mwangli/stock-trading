// AI_GENERATE_START-

import CommandWorkspace from './CommandWorkspace';
import { webCommandTransport } from './transport';

export default function CommandsPage() {
  return <CommandWorkspace transport={webCommandTransport} />;
}

// AI_GENERATE_END-
