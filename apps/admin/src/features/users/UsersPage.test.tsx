import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

import { UsersPage } from './UsersPage';

// Render the page on its own: no QueryClient and no live API.
const updateMutate = vi.fn();
const createMutate = vi.fn();
let users: unknown[];

vi.mock('@/features/location/useLocation', () => ({
  useLocation: () => ({ locations: [{ id: 1, name: 'Hulimavu' }] }),
}));
vi.mock('./user-queries', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./user-queries')>();
  return {
    ...actual,
    useUsers: () => ({ data: users, isLoading: false, isError: false }),
    useCreateUser: () => ({ mutate: createMutate, isPending: false }),
    useUpdateUser: () => ({ mutate: updateMutate, isPending: false }),
    useDeactivateUser: () => ({ mutate: vi.fn() }),
  };
});

function user(over: Record<string, unknown>): Record<string, unknown> {
  return {
    id: 1,
    username: 'desk-1',
    role: 'staff',
    location_id: 1,
    is_active: true,
    can_view_past_bookings: false,
    ...over,
  };
}

const rowBox = (name: string): HTMLInputElement =>
  screen.getByLabelText(`Can view past bookings for ${name}`) as HTMLInputElement;

describe('UsersPage: can view past bookings', () => {
  beforeEach(() => {
    updateMutate.mockReset();
    createMutate.mockReset();
    users = [
      user({ id: 1, username: 'desk-1' }),
      user({ id: 2, username: 'desk-2', role: 'receptionist', can_view_past_bookings: true }),
      user({ id: 3, username: 'boss', role: 'admin', location_id: null }),
    ];
  });

  it('shows the saved choice for staff and receptionists', () => {
    render(<UsersPage />);
    expect(screen.getByText('Past bookings')).toBeInTheDocument();
    expect(rowBox('desk-1').checked).toBe(false);
    expect(rowBox('desk-2').checked).toBe(true);
  });

  it('offers no checkbox for an admin, who always sees every date', () => {
    render(<UsersPage />);
    expect(screen.queryByLabelText('Can view past bookings for boss')).not.toBeInTheDocument();
    expect(screen.getByText('Always')).toBeInTheDocument();
  });

  it('allows past bookings when the box is ticked', () => {
    render(<UsersPage />);
    fireEvent.click(rowBox('desk-1'));
    expect(updateMutate).toHaveBeenCalledWith({ can_view_past_bookings: true });
  });

  it('takes the access away when the box is unticked', () => {
    render(<UsersPage />);
    fireEvent.click(rowBox('desk-2'));
    expect(updateMutate).toHaveBeenCalledWith({ can_view_past_bookings: false });
  });
});

describe('UsersPage: new user form', () => {
  beforeEach(() => {
    createMutate.mockReset();
    users = [];
  });

  function fillAndAdd(): void {
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'front-desk' } });
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'long-enough-1' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add user' }));
  }

  it('starts with past bookings off', () => {
    render(<UsersPage />);
    expect((screen.getByLabelText('Can view past bookings') as HTMLInputElement).checked).toBe(
      false,
    );
    fillAndAdd();
    expect(createMutate.mock.calls[0][0]).toMatchObject({
      username: 'front-desk',
      role: 'staff',
      can_view_past_bookings: false,
    });
  });

  it('creates the user with past bookings allowed when the box is ticked', () => {
    render(<UsersPage />);
    fireEvent.click(screen.getByLabelText('Can view past bookings'));
    fillAndAdd();
    expect(createMutate.mock.calls[0][0]).toMatchObject({ can_view_past_bookings: true });
  });

  it('hides the box for an admin and sends false', () => {
    render(<UsersPage />);
    fireEvent.click(screen.getByLabelText('Can view past bookings'));
    fireEvent.change(screen.getByLabelText('Role'), { target: { value: 'admin' } });

    expect(screen.queryByLabelText('Can view past bookings')).not.toBeInTheDocument();
    fillAndAdd();
    expect(createMutate.mock.calls[0][0]).toMatchObject({
      role: 'admin',
      location_id: null,
      can_view_past_bookings: false,
    });
  });
});
