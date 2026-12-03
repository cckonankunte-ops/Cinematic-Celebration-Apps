/**
 * Zod schema for the Meta ads tracking form. Mirrors the API: the Pixel ID is
 * digits only (or empty), and tracking can only be on while a Pixel ID is set.
 */

import { z } from 'zod';

export const metaFormSchema = z
  .object({
    enabled: z.boolean(),
    pixel_id: z
      .string()
      .trim()
      .max(32, 'The Pixel ID is too long')
      .regex(/^\d*$/, 'The Pixel ID must contain digits only'),
  })
  .refine((v) => !v.enabled || v.pixel_id !== '', {
    path: ['pixel_id'],
    message: 'Add the Pixel ID before turning tracking on',
  });

export type MetaFormValues = z.infer<typeof metaFormSchema>;
