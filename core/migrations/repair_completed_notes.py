"""Give jobs that were already Completed the automatic completion note.

From now on the note is added when a job is moved to Completed. Jobs finished
before that feature existed would otherwise show the customer no next step, so
each one gets the same note, dated when the job was completed.
"""

from django.db import migrations

# A copy, not an import of services.COMPLETED_REPAIR_NOTE: a migration must keep
# working even if that wording changes later.
COMPLETED_REPAIR_NOTE = (
    "The job is completed, check the invoice and pay at the workshop. "
    "(If the invoice does not appear yet, don't worry, it is being prepared "
    "and will be ready for you shortly.)"
)


def add_completion_notes(apps, schema_editor):
    Repair = apps.get_model("core", "Repair")
    RepairNote = apps.get_model("core", "RepairNote")
    completed = Repair.objects.filter(Status="Completed").exclude(
        notes__Note=COMPLETED_REPAIR_NOTE
    ).select_related("TechnicianID__StaffID")
    for repair in completed:
        technician = repair.TechnicianID
        staff = technician.StaffID if technician else None
        note = RepairNote.objects.create(
            RepairID=repair,
            StaffID=staff,
            StaffName=f"{staff.FirstName} {staff.LastName}" if staff else "System",
            StatusAtTime="Completed",
            Note=COMPLETED_REPAIR_NOTE,
        )
        if repair.CompletedAt:
            # CreatedAt is auto_now_add, so the real completion time is set after.
            RepairNote.objects.filter(pk=note.pk).update(CreatedAt=repair.CompletedAt)


class Migration(migrations.Migration):

    dependencies = [
        ('core', 'repair_notes'),
    ]

    operations = [
        migrations.RunPython(add_completion_notes, migrations.RunPython.noop),
    ]
