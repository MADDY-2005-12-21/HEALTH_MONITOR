#!/usr/bin/env python3
"""
HealthAI Database Migration Script
Upgrades from old schema (username-based) to new schema (phone-based)
"""

import sqlite3
import os
from datetime import datetime

DB = 'health.db'

def backup_database():
    """Create backup of current database"""
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    backup_file = f'health.db.backup_{timestamp}'

    if os.path.exists(DB):
        os.system(f'cp {DB} {backup_file}')
        print(f"✓ Backup created: {backup_file}")
        return backup_file
    return None

def migrate_database():
    """Migrate from old schema to new schema"""
    print("\n" + "="*60)
    print("  HealthAI Database Migration")
    print("="*60 + "\n")

    # Step 1: Backup
    print("Step 1: Backing up database...")
    backup = backup_database()

    if not backup:
        print("✗ No existing database found")
        return False

    # Step 2: Connect
    print("\nStep 2: Connecting to database...")
    try:
        con = sqlite3.connect(DB)
        c = con.cursor()
        print("✓ Connected")
    except Exception as e:
        print(f"✗ Error: {e}")
        return False

    # Step 3: Check old table structure
    print("\nStep 3: Checking table structure...")
    try:
        old_cols = [col[1] for col in c.execute("PRAGMA table_info(users)").fetchall()]
        print(f"  Current columns: {old_cols}")

        if 'phone' in old_cols:
            print("✓ Table already has 'phone' column - migration complete!")
            con.close()
            return True

        print("  Missing columns: phone, name, specialty, location, created_at")
    except Exception as e:
        print(f"✗ Error reading schema: {e}")
        con.close()
        return False

    # Step 4: Add missing columns
    print("\nStep 4: Adding missing columns...")
    try:
        c.execute("ALTER TABLE users ADD COLUMN phone TEXT UNIQUE")
        print("  ✓ Added 'phone'")
    except:
        print("  ⚠ 'phone' column may already exist")

    try:
        c.execute("ALTER TABLE users ADD COLUMN name TEXT")
        print("  ✓ Added 'name'")
    except:
        print("  ⚠ 'name' column may already exist")

    try:
        c.execute("ALTER TABLE users ADD COLUMN specialty TEXT")
        print("  ✓ Added 'specialty'")
    except:
        print("  ⚠ 'specialty' column may already exist")

    try:
        c.execute("ALTER TABLE users ADD COLUMN location TEXT")
        print("  ✓ Added 'location'")
    except:
        print("  ⚠ 'location' column may already exist")

    try:
        c.execute("ALTER TABLE users ADD COLUMN created_at DATETIME DEFAULT CURRENT_TIMESTAMP")
        print("  ✓ Added 'created_at'")
    except:
        print("  ⚠ 'created_at' column may already exist")

    # Step 5: Migrate data (username → phone)
    print("\nStep 5: Migrating existing data...")
    try:
        users = c.execute("SELECT id, username FROM users WHERE phone IS NULL").fetchall()

        if users:
            count = 0
            for user_id, username in users:
                # Use username as phone number (pad if needed)
                phone = username[:15] if len(username) >= 10 else username.ljust(10, '0')
                try:
                    c.execute("UPDATE users SET phone=? WHERE id=?", (phone, user_id))
                    count += 1
                except:
                    pass

            con.commit()
            print(f"  ✓ Migrated {count} existing users (username → phone)")
        else:
            print("  ℹ No existing users to migrate")
    except Exception as e:
        print(f"  ✗ Error migrating data: {e}")
        con.close()
        return False

    # Step 6: Verify
    print("\nStep 6: Verifying new schema...")
    try:
        new_cols = [col[1] for col in c.execute("PRAGMA table_info(users)").fetchall()]
        print(f"  New columns: {new_cols}")

        required = ['id', 'phone', 'password', 'name', 'role']
        if all(col in new_cols for col in required):
            print("  ✓ All required columns present")
        else:
            missing = [col for col in required if col not in new_cols]
            print(f"  ✗ Missing: {missing}")
    except Exception as e:
        print(f"  ✗ Error: {e}")
        con.close()
        return False

    # Step 7: Complete
    try:
        con.commit()
        con.close()
        print("\n" + "="*60)
        print("✓ MIGRATION COMPLETE!")
        print("="*60)
        print(f"\nYou can now:")
        print("  1. Run: python app.py")
        print("  2. Visit: http://localhost:5000/register")
        print("  3. Create new accounts with phone numbers")
        print("\nBackup saved as:", backup)
        return True
    except Exception as e:
        print(f"\n✗ Error finalizing: {e}")
        return False

def rebuild_database():
    """Completely rebuild database with new schema (WARNING: data loss)"""
    print("\n" + "="*60)
    print("  WARNING: This will delete and recreate the database!")
    print("="*60)
    response = input("\nType 'YES I AM SURE' to continue: ").strip()

    if response != 'YES I AM SURE':
        print("Cancelled.")
        return False

    print("\nBacking up current database...")
    backup_database()

    print("Removing old database...")
    if os.path.exists(DB):
        os.remove(DB)
        print("✓ Old database removed")

    print("Database will be recreated on first run of app.py")
    print("\nNext steps:")
    print("  1. Run: python app.py")
    print("  2. Let it initialize, then Ctrl+C")
    print("  3. Run: python account_manager.py")
    print("  4. Add your accounts")

    return True

if __name__ == '__main__':
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == '--rebuild':
        rebuild_database()
    else:
        success = migrate_database()

        if not success:
            print("\n⚠ Migration had issues. Try one of these:")
            print("  Option A: python migrate_db.py --rebuild")
            print("  Option B: Restore backup and try again")
            sys.exit(1)
