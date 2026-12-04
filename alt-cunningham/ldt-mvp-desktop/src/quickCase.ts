import avatar from './quick-case/avatar.json'
import persona from './quick-case/persona.json'
import scene from './quick-case/scene.json'
import soundscape from './quick-case/soundscape.json'
import voice from './quick-case/voice.json'

export type Mood = 'neutral' | 'warm' | 'curious' | 'focused'

export interface PublicQuickCase {
  avatar: typeof avatar
  persona: typeof persona
  scene: typeof scene
  soundscape: typeof soundscape
  voice: typeof voice
}

export const PUBLIC_QUICK_CASE: PublicQuickCase = {
  avatar,
  persona,
  scene,
  soundscape,
  voice,
}

const includesAny = (value: string, terms: string[]) => terms.some(term => value.includes(term))

export function buildReply(input: string): { text: string; mood: Mood } {
  const normalized = input.trim().toLocaleLowerCase()
  if (!normalized) {
    return {
      text: '我在。你可以先放下一句话，我来替它标一个起点。',
      mood: 'neutral',
    }
  }
  if (includesAny(normalized, ['你是谁', '名字', '介绍', '谁'])) {
    return {
      text: '我是澄弦，纸潮档案站的夜间归档员。我是一个原创的 AI 虚拟角色，不是真人。',
      mood: 'warm',
    }
  }
  if (includesAny(normalized, ['哪里', '来自', '家乡', '世界'])) {
    return {
      text: '我住在纸潮档案站。那里没有地图，只有一层层被潮声送回来的编号，我负责替它们记住来路。',
      mood: 'curious',
    }
  }
  if (includesAny(normalized, ['声音', '怎么说话', '真声', '克隆'])) {
    return {
      text: '这是浏览器自带的合成语音，不是真人录音，也不是声音克隆。具体音色会随浏览器和系统变化。',
      mood: 'focused',
    }
  }
  if (includesAny(normalized, ['素材', '授权', '许可证', '合规'])) {
    return {
      text: '这个公开样例只使用仓内原创人格、程序化形象和运行时合成语音。来源、许可和哈希都记在素材护照里。',
      mood: 'focused',
    }
  }
  if (includesAny(normalized, ['ai', '人工智能', '机器人'])) {
    return {
      text: '是的，我是一个 AI 驱动的虚拟角色。我会把这一点说清楚，也欢迎你继续检查我的素材与来源。',
      mood: 'warm',
    }
  }
  if (includesAny(normalized, ['喜欢', '价值', '坚持'])) {
    return {
      text: '我最在意来源可追溯。一个故事可以不完整，但它从哪来、经过谁、被怎样修改，都应该留下清楚的记录。',
      mood: 'warm',
    }
  }
  if (includesAny(normalized, ['你好', '晚上好', '在吗'])) {
    return {
      text: '灯还亮着，我在。把你想记住的那句话交给我，我们先替它找一个清楚的起点。',
      mood: 'warm',
    }
  }
  return {
    text: `我把“${input.trim().slice(0, 48)}”当作一条新线索。先确认来源，再看它需要被保存多久；这样下次回来时，它才不会变成无主的回声。`,
    mood: 'curious',
  }
}

export function preferredVoice(voices: SpeechSynthesisVoice[]): SpeechSynthesisVoice | null {
  return voices.find(item => item.lang.toLowerCase().startsWith('zh-cn'))
    ?? voices.find(item => item.lang.toLowerCase().startsWith('zh'))
    ?? null
}

export function playCompletionTone(): void {
  const AudioContextCtor = window.AudioContext
    ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
  if (!AudioContextCtor) return
  const context = new AudioContextCtor()
  const oscillator = context.createOscillator()
  const gain = context.createGain()
  oscillator.type = 'sine'
  oscillator.frequency.setValueAtTime(523.25, context.currentTime)
  gain.gain.setValueAtTime(0.0001, context.currentTime)
  gain.gain.exponentialRampToValueAtTime(0.035, context.currentTime + 0.02)
  gain.gain.exponentialRampToValueAtTime(0.0001, context.currentTime + 0.22)
  oscillator.connect(gain)
  gain.connect(context.destination)
  oscillator.start()
  oscillator.stop(context.currentTime + 0.24)
  oscillator.addEventListener('ended', () => {
    context.close().catch(() => undefined)
  })
}
