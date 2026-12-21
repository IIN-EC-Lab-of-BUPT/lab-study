// DeepSeek Harness 入口：把 skills/study/SKILL.md 注册成 DSH 技能。
// 学习逻辑都在 Python 的 MCP 服务里（见 cordis.patch.yml），这里不重复实现。

import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'

const SKILL_URL = new URL('../skills/study/SKILL.md', import.meta.url)
const BUNDLED_SKILL_RANK = 600 // 与 @deepseek-ai/dsh-skill 的同名常量一致：用户自己的同名技能优先

/** 拆开 SKILL.md 的 frontmatter 和正文；只需要 name、description 两个单行字段。 */
export function parseSkill(text) {
  const match = /^---\r?\n([\s\S]*?)\r?\n---\r?\n([\s\S]*)$/.exec(text)
  const field = key => match && new RegExp(`^${key}:[ \\t]*(.+?)[ \\t]*\\r?$`, 'm').exec(match[1])?.[1]
  const name = field('name')
  const description = field('description')
  if (!name || !description) throw new Error('lab-study: SKILL.md 缺少 name 或 description')
  return { name, description, content: match[2].trim() }
}

async function loadSkill() {
  const { name, description, content } = parseSkill(await readFile(SKILL_URL, 'utf8'))
  const summary = {
    name,
    description,
    invocation: { modelInvocable: true, userInvocable: true },
    provider: 'lab-study',
    source: 'bundled',
    resourceBase: { kind: 'directory', path: fileURLToPath(new URL('./', SKILL_URL)) },
  }
  return { summary, content }
}

export const name = 'lab-study'
export const inject = ['skills']

export function apply(ctx) {
  ctx.skills.registerProvider(() => ({
    name: 'lab-study',
    async list() {
      const { summary } = await loadSkill()
      return [{ ...summary, rank: BUNDLED_SKILL_RANK, locator: SKILL_URL }]
    },
    async get() {
      const { summary, content } = await loadSkill()
      return { ...summary, content }
    },
  }))
}
