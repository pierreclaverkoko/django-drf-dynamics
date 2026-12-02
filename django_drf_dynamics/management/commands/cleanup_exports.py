from django.core.management.base import BaseCommand

from django_drf_dynamics.exports.runner import cleanup_expired


class Command(BaseCommand):
    help = "Delete expired list-export files/jobs and fail stale ones."

    def handle(self, *args, **options):
        result = cleanup_expired()
        self.stdout.write(f"expired={result['expired']} stale={result['stale']} purged={result['purged']}")
