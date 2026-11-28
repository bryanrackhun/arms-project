"""Store the booked car model on the appointment itself.

Booking no longer creates or links a Vehicle: the customer's car model is kept
as plain text in ``Appointments.CarModel`` and the vehicle is linked only at
check-in. Existing appointments get a value so the column can be required:
the linked vehicle's ``Model`` where ``VehicleID`` is set, and an empty string
otherwise. Existing ``VehicleID`` links are left exactly as they are.
"""

from django.db import migrations, models


def backfill_car_model(apps, schema_editor):
    Appointment = apps.get_model("core", "Appointment")
    linked = Appointment.objects.filter(VehicleID__isnull=False).select_related(
        "VehicleID"
    )
    for appointment in linked:
        # Vehicle.Model is also 40 characters, but slice anyway so a longer
        # value can never break the migration.
        appointment.CarModel = (appointment.VehicleID.Model or "")[:40]
        appointment.save(update_fields=["CarModel"])


class Migration(migrations.Migration):

    dependencies = [
        ("core", "repair_completed_notes"),
    ]

    operations = [
        # The empty-string default fills every existing row (including those
        # with no vehicle) and is dropped straight after, so new bookings must
        # supply a value.
        migrations.AddField(
            model_name="appointment",
            name="CarModel",
            field=models.CharField(
                db_column="CarModel",
                default="",
                help_text="Car model given at booking; a hint for check-in, not a link.",
                max_length=40,
            ),
            preserve_default=False,
        ),
        migrations.RunPython(backfill_car_model, migrations.RunPython.noop),
    ]
