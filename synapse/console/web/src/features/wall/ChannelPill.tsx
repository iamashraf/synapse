import { Pill } from '@/ui';
import { messages } from './messages';

/** 'Call' for voice, 'Chat' for chat, 'Chat and call' for chat+voice, 'Other' for any value we do not know. */
export function ChannelPill({ channel }: { readonly channel: string }) {
  // Neutral: --human means a person holds the call, and the channel says nothing about who does.
  if (channel === 'voice') return <Pill tone="unverified" icon="phone">{messages.channels.voice}</Pill>;
  if (channel === 'chat') return <Pill tone="unverified" icon="message">{messages.channels.chat}</Pill>;
  if (channel === 'chat+voice') return <Pill tone="unverified" icon="phone">{messages.channels.chatVoice}</Pill>; // a chat that moved to a call (call-state voice-leg)
  return <Pill tone="unverified" icon="info">{messages.channels.other}</Pill>;
}
