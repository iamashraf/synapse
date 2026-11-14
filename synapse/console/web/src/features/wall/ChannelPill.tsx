import { Pill } from '@/ui';
import { messages } from './messages';

/** 'Call' for voice, 'Chat' for chat, 'Other' for any value we do not know. */
export function ChannelPill({ channel }: { readonly channel: string }) {
  if (channel === 'voice') return <Pill tone="human" icon="phone">{messages.channels.voice}</Pill>;
  if (channel === 'chat') return <Pill tone="human" icon="message">{messages.channels.chat}</Pill>;
  return <Pill tone="unverified" icon="info">{messages.channels.other}</Pill>;
}
