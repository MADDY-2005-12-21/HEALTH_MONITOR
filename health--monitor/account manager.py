#!/usr/bin/env python3
"""
HealthAI Account Manager
Easily add, update, or delete user accounts from the command line
"""

import sqlite3
import sys
from werkzeug.security import generate_password_hash, check_password_hash

DB = 'health.db'

def get_db():
    return sqlite3.connect(DB)

def print_header(text):
    print(f"\n{'='*50}")
    print(f"  {text}")
    print(f"{'='*50}\n")

def print_success(msg):
    print(f"✓ {msg}")

def print_error(msg):
    print(f"✗ {msg}")

def print_info(msg):
    print(f"ℹ {msg}")

# ── ADD USER ──────────────────────────────────────────────────────────

def add_user(phone, password, name, role='patient', specialty=None, location=None):
    """Add a new user"""
    if len(phone) < 10 or not phone.isdigit():
        print_error("Phone must be at least 10 digits")
        return False

    if len(password) < 6:
        print_error("Password must be at least 6 characters")
        return False

    if not name:
        print_error("Name is required")
        return False

    if role not in ['patient', 'doctor']:
        print_error("Role must be 'patient' or 'doctor'")
        return False

    hashed_pw = generate_password_hash(password)

    try:
        with get_db() as con:
            con.execute('''
                INSERT INTO users (phone, password, name, role, specialty, location)
                VALUES (?, ?, ?, ?, ?, ?)
            ''', (phone, hashed_pw, name, role, specialty, location))

        print_success(f"{role.title()} '{name}' added (Phone: {phone})")
        return True
    except sqlite3.IntegrityError:
        print_error(f"Phone {phone} already exists")
        return False
    except Exception as e:
        print_error(f"Database error: {e}")
        return False

# ── LIST USERS ────────────────────────────────────────────────────────

def list_users(role=None):
    """List all users or filter by role"""
    try:
        with get_db() as con:
            if role:
                users = con.execute(
                    "SELECT id, phone, name, role, specialty FROM users WHERE role=? ORDER BY created_at DESC",
                    (role,)
                ).fetchall()
                title = f"All {role.upper()}S ({len(users)})"
            else:
                users = con.execute(
                    "SELECT id, phone, name, role, specialty FROM users ORDER BY created_at DESC"
                ).fetchall()
                title = f"All Users ({len(users)})"

        if not users:
            print_info(f"No users found")
            return

        print_header(title)
        print(f"{'ID':<4} {'Phone':<12} {'Name':<25} {'Role':<10} {'Specialty':<20}")
        print("-" * 80)

        for u in users:
            spec = u[4] if u[4] else "—"
            print(f"{u[0]:<4} {u[1]:<12} {u[2]:<25} {u[3]:<10} {spec:<20}")
    except Exception as e:
        print_error(f"Error listing users: {e}")

# ── GET USER ───────────────────────────────────────────────────────────

def get_user(phone):
    """Get user details by phone"""
    try:
        with get_db() as con:
            user = con.execute(
                "SELECT id, phone, name, role, specialty, location, created_at FROM users WHERE phone=?",
                (phone,)
            ).fetchone()

        if not user:
            print_error(f"User not found: {phone}")
            return None

        print_header(f"User Details: {user[2]}")
        print(f"ID:         {user[0]}")
        print(f"Phone:      {user[1]}")
        print(f"Name:       {user[2]}")
        print(f"Role:       {user[3].upper()}")
        print(f"Specialty:  {user[4] or '—'}")
        print(f"Location:   {user[5] or '—'}")
        print(f"Created:    {user[6]}")

        return user
    except Exception as e:
        print_error(f"Error: {e}")
        return None

# ── UPDATE PASSWORD ───────────────────────────────────────────────────

def reset_password(phone, new_password):
    """Reset a user's password"""
    if len(new_password) < 6:
        print_error("Password must be at least 6 characters")
        return False

    try:
        hashed_pw = generate_password_hash(new_password)
        with get_db() as con:
            result = con.execute(
                "UPDATE users SET password=? WHERE phone=?",
                (hashed_pw, phone)
            )

        if result.rowcount == 0:
            print_error(f"User not found: {phone}")
            return False

        print_success(f"Password reset for {phone}")
        return True
    except Exception as e:
        print_error(f"Error: {e}")
        return False

# ── UPDATE USER ───────────────────────────────────────────────────────

def update_user(phone, **kwargs):
    """Update user fields (name, specialty, location, etc.)"""
    if not kwargs:
        print_error("No fields to update")
        return False

    allowed_fields = {'name', 'specialty', 'location'}
    fields = {k: v for k, v in kwargs.items() if k in allowed_fields and v is not None}

    if not fields:
        print_error("Invalid fields. Allowed: name, specialty, location")
        return False

    try:
        with get_db() as con:
            set_clause = ", ".join([f"{k}=?" for k in fields.keys()])
            values = list(fields.values()) + [phone]

            result = con.execute(f"UPDATE users SET {set_clause} WHERE phone=?", values)

        if result.rowcount == 0:
            print_error(f"User not found: {phone}")
            return False

        print_success(f"Updated user {phone}")
        for k, v in fields.items():
            print(f"  {k}: {v}")
        return True
    except Exception as e:
        print_error(f"Error: {e}")
        return False

# ── DELETE USER ───────────────────────────────────────────────────────

def delete_user(phone, confirm=False):
    """Delete a user"""
    if not confirm:
        print_error("Use delete_user(phone, confirm=True) to delete")
        return False

    try:
        with get_db() as con:
            user = con.execute("SELECT name, role FROM users WHERE phone=?", (phone,)).fetchone()

            if not user:
                print_error(f"User not found: {phone}")
                return False

            con.execute("DELETE FROM users WHERE phone=?", (phone,))

        print_success(f"Deleted {user[1]} '{user[0]}' ({phone})")
        return True
    except Exception as e:
        print_error(f"Error: {e}")
        return False

# ── BULK ADD ───────────────────────────────────────────────────────────

def bulk_add_doctors(doctors_list):
    """
    Add multiple doctors at once
    Format: [(phone, name, specialty, password), ...]
    """
    count = 0
    for phone, name, specialty, password in doctors_list:
        if add_user(phone, password, name, role='doctor', specialty=specialty):
            count += 1

    print_info(f"Added {count}/{len(doctors_list)} doctors")
    return count == len(doctors_list)

# ── VERIFY PASSWORD ───────────────────────────────────────────────────

def verify_password(phone, password):
    """Check if password is correct for a user"""
    try:
        with get_db() as con:
            user = con.execute("SELECT password FROM users WHERE phone=?", (phone,)).fetchone()

        if not user:
            print_error(f"User not found: {phone}")
            return False

        pw_hash = user[0]
        if check_password_hash(pw_hash, password):
            print_success(f"Password is correct for {phone}")
            return True
        else:
            print_error(f"Password is incorrect for {phone}")
            return False
    except Exception as e:
        print_error(f"Error: {e}")
        return False

# ── INTERACTIVE MENU ──────────────────────────────────────────────────

def interactive_menu():
    """Interactive CLI menu"""
    while True:
        print_header("HealthAI Account Manager")
        print("""
1. Add Patient
2. Add Doctor
3. List All Users
4. List Doctors Only
5. List Patients Only
6. Get User Details
7. Reset Password
8. Update User Info
9. Delete User
10. Verify Password
0. Exit
        """)

        choice = input("Choose option (0-10): ").strip()

        if choice == '0':
            print("Goodbye! 👋")
            break
        elif choice == '1':
            phone = input("Phone: ").strip()
            password = input("Password: ").strip()
            name = input("Name: ").strip()
            add_user(phone, password, name, role='patient')
        elif choice == '2':
            phone = input("Phone: ").strip()
            password = input("Password: ").strip()
            name = input("Name: ").strip()
            specialty = input("Specialty: ").strip()
            add_user(phone, password, name, role='doctor', specialty=specialty)
        elif choice == '3':
            list_users()
        elif choice == '4':
            list_users(role='doctor')
        elif choice == '5':
            list_users(role='patient')
        elif choice == '6':
            phone = input("Phone: ").strip()
            get_user(phone)
        elif choice == '7':
            phone = input("Phone: ").strip()
            new_pw = input("New password: ").strip()
            reset_password(phone, new_pw)
        elif choice == '8':
            phone = input("Phone: ").strip()
            print("(leave blank to skip)")
            name = input("Name: ").strip() or None
            specialty = input("Specialty: ").strip() or None
            location = input("Location: ").strip() or None
            update_user(phone, name=name, specialty=specialty, location=location)
        elif choice == '9':
            phone = input("Phone: ").strip()
            confirm = input(f"Really delete {phone}? (yes/no): ").strip().lower() == 'yes'
            delete_user(phone, confirm=confirm)
        elif choice == '10':
            phone = input("Phone: ").strip()
            password = input("Password: ").strip()
            verify_password(phone, password)
        else:
            print_error("Invalid option")

# ── EXAMPLES ──────────────────────────────────────────────────────────

if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--examples':
        print_header("Example: Add Single Patient")
        print("""
        from account_manager import add_user
        add_user('9876543210', 'patient123', 'Madhavan V', role='patient')
        """)

        print_header("Example: Add Multiple Doctors")
        print("""
        from account_manager import bulk_add_doctors
        doctors = [
            ('9111111111', 'Dr. Priya Sharma', 'Cardiologist', 'doctor123'),
            ('9222222222', 'Dr. Arjun Mehta', 'General Physician', 'doctor123'),
            ('9333333333', 'Dr. Kavitha Rajan', 'Pulmonologist', 'doctor123'),
        ]
        bulk_add_doctors(doctors)
        """)

        print_header("Example: Reset Password")
        print("""
        from account_manager import reset_password
        reset_password('9876543210', 'newpassword123')
        """)
    else:
        # Run interactive menu
        interactive_menu()
