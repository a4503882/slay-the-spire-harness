export const PHASES = {
  idle: ['待启程', 'idle'], starting: ['准备新局', 'busy'], paused: ['已暂停', 'paused'],
  pausing: ['等待暂停', 'busy'], thinking: ['模型思考中', 'busy'], playing: ['自动进行中', 'live'],
  stopping: ['正在结束', 'busy'], closing: ['正在关闭', 'busy'], finished: ['本局已结束', 'idle'],
};
export const KINDS = {combat: '战斗', combat_reward: '战斗奖励', card_reward: '选牌奖励',
  map: '路线选择', neow: '涅奥的祝福', event: '事件', rest: '休息处', shop: '商店',
  treasure: '宝箱', boss_reward: '首领奖励', hand_select: '手牌选择', grid_select: '牌组选择',
  game_over: '冒险结束', victory: '胜利', unsupported: '未支持的界面'};
export const INTENTS = {ATTACK: '攻击', ATTACK_BUFF: '攻击 · 强化', ATTACK_DEBUFF: '攻击 · 削弱',
  ATTACK_DEFEND: '攻击 · 防御', BUFF: '强化', DEBUFF: '削弱', STRONG_DEBUFF: '强力削弱',
  DEFEND: '防御', DEFEND_BUFF: '防御 · 强化', SLEEP: '沉睡', STUN: '眩晕', UNKNOWN: '未知意图'};
export function count(value) {return Number.isFinite(value) ? value.toLocaleString('zh-CN') : '—';}
export function duration(seconds) {
  if (!Number.isFinite(seconds)) return '—';
  const n = Math.max(0, Math.floor(seconds));
  return n >= 3600 ? `${Math.floor(n/3600)}:${String(Math.floor(n%3600/60)).padStart(2,'0')}:${String(n%60).padStart(2,'0')}`
    : `${Math.floor(n/60)}:${String(n%60).padStart(2,'0')}`;
}
export function ratio(value, max) {return Number.isFinite(value) && Number.isFinite(max) && max > 0 ? Math.max(0,Math.min(100,value/max*100)) : 0;}
export function status(state) {return PHASES[state?.status] ?? PHASES.idle;}
export function cardName(card) {return card?.name || card?.card_id || '未知卡牌';}
export function cardType(card) {return ({ATTACK:'攻击',SKILL:'技能',POWER:'能力',CURSE:'诅咒',STATUS:'状态'})[card?.type] ?? '卡牌';}
export function cardCost(card) {const n=card?.cost_for_turn ?? card?.cost; return n === -1 ? 'X' : n === -2 ? '—' : count(n);}
export function cardFacts(card) {
  const parts=[];
  if (Number.isFinite(card.damage) && card.damage > 0) parts.push(`${card.damage} 伤害`);
  if (Number.isFinite(card.block) && card.block > 0) parts.push(`${card.block} 格挡`);
  return parts.join(' · ') || card.description || cardType(card);
}
export function capabilities(state) {
  const closing = ['closing','stopping'].includes(state?.status);
  return {start: !!state && state.runtime_mode!=='steam_live' && !state.active && !closing, pause: !!state?.ready && !state.paused,
    resume: !!state?.ready && state.paused, stop: !!state?.active && !closing, chat: !!state?.ready && !closing};
}
export function outcome(value) {return ({DEFEAT_COMBAT:'战斗败北',VICTORY_ACT3:'第三幕胜利',VICTORY_ACT4:'第四幕胜利',
  OPERATOR_STOPPED:'主动结束',TRUNCATED_MODEL_CALL_LIMIT:'达到调用预算',TRUNCATED_DECISION_LIMIT:'达到动作预算',
  TRUNCATED_TIME_LIMIT:'达到时间预算'})[value] ?? value ?? '—';}
export function freshEntries(entries,cursor) {return entries.filter(entry=>entry.id>cursor);}
