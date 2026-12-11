from django.core.management.base import BaseCommand, CommandError

from communication_hub import mailbox


class Command(BaseCommand):
    help = 'Import the new mails of the SpaceMail inbox into the Communication Hub.'

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=mailbox.DEFAULT_DAYS)

    def handle(self, *args, **options):
        try:
            result = mailbox.fetch(days=options['days'])
        except mailbox.MailboxError as error:
            raise CommandError(str(error)) from error
        self.stdout.write(
            f"{result['new']} new, {result['failed']} unreadable, "
            f"{result['remaining']} left for the next run."
        )
