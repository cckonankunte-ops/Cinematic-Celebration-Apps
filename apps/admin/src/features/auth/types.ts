/**
 * Auth domain types mirroring the API's `CurrentUserRead` schema.
 * `location_id` is null for admins (who see all locations).
 */

/** receptionist = staff + the lead CRM (see `roles.ts`). */
export type UserRole = 'admin' | 'staff' | 'receptionist';

/** The authenticated user returned by `/auth/login` and `/auth/me`. */
export interface AuthUser {
  id: number;
  username: string;
  role: UserRole;
  location_id: number | null;
  /**
   * The effective permission, decided by the API: always true for admins; for staff
   * and receptionists the checkbox an admin set. Only decides what the Bookings
   * page offers; the API enforces it.
   */
  can_view_past_bookings: boolean;
}
