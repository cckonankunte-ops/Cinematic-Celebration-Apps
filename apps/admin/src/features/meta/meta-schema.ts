/**
 * Zod schema for the Meta ads tracking form. Mirrors the API: the Pixel ID is
 * digits only (or empty), tracking can only be on while a Pixel ID is set, server
 * events need tracking on, and the Test Event Code uses letters, digits, - and _.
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
    // Undefined while the checkbox is disabled (no token on the server): unchanged.
    server_enabled: z.boolean().optional(),
    test_event_code: z
      .string()
      .trim()
      .max(64, 'The Test Event Code is too long')
      .regex(/^[A-Za-z0-9_-]*$/, 'The Test Event Code may use only letters, digits, - and _'),
  })
  .refine((v) => !v.enabled || v.pixel_id !== '', {
    path: ['pixel_id'],
    message: 'Add the Pixel ID before turning tracking on',
  })
  .refine((v) => !v.server_enabled || v.enabled, {
    path: ['server_enabled'],
    message: 'Turn tracking on before turning server events on',
  });

export type MetaFormValues = z.infer<typeof metaFormSchema>;
