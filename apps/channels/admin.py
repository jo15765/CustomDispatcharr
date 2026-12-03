from django.contrib import admin
from .models import Stream, Channel, ChannelGroup

@admin.register(Stream)
class StreamAdmin(admin.ModelAdmin):
    list_display = (
        'id',
        'name',
        'channel_group',
        'url',
        'current_viewers',
        'updated_at',
    )

    list_filter = ('channel_group',)

    search_fields = ('id', 'name', 'url', 'channel_group__name')

    ordering = ('-updated_at',)

@admin.register(Channel)
class ChannelAdmin(admin.ModelAdmin):
    list_display = (
        'id',
        'channel_number',
        'uuid',
        'name',
        'channel_group',
        'epg_data'
    )
    list_filter = ('channel_group',)
    search_fields = ('id', 'name', 'channel_group__name', 'epg_data')
    ordering = ('channel_number',)

@admin.register(ChannelGroup)
class ChannelGroupAdmin(admin.ModelAdmin):
    list_display = ('id', 'name')
    search_fields = ('id', 'name')
