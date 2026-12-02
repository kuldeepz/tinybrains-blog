import { defineCollection } from 'astro:content';
import { glob } from 'astro/loaders';
import { z } from 'astro/zod';
import { SITE } from './config';

const posts = defineCollection({
  loader: glob({ pattern: '**/*.{md,mdx}', base: './src/content/posts' }),
  schema: z.object({
    title: z.string(),
    description: z.string(),
    date: z.coerce.date(),
    updated: z.coerce.date().optional(),
    topic: z.string(),
    level: z.enum(['Beginner', 'Practitioner', 'Expert']),
    type: z.enum(['Article', 'Tutorial', 'Deep dive']),
    tags: z.array(z.string()).default([]),
    tldr: z.string(),
    takeaways: z.array(z.string()).default([]),
    cover: z.string().optional(),
    sources: z.array(z.object({ title: z.string(), url: z.string() })).default([]),
    author: z.string().default(SITE.author.name),
    draft: z.boolean().default(false),
    version: z.number().default(1),
    code: z.string().regex(/^[a-z0-9][a-z0-9-]{0,120}$/).optional(),   // folder of the post's example code in SITE.examplesRepo
    codeVideo: z.string().regex(/^[A-Za-z0-9_-]{11}$/).optional(),   // the agent-coding video of the post
    youtube: z.string().regex(/^[A-Za-z0-9_-]{11}$/).optional(),   // the post's video, added after it's on YouTube
  }),
});

export const collections = { posts };
