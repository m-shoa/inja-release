"""
Custom widgets for Persian date display.
"""

from django import forms
from datetime import datetime
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime


try:
    import jdatetime
    JALALI_AVAILABLE = True
except ImportError:
    JALALI_AVAILABLE = False


def _parse_aware_datetime(value):
    if not value:
        return None

    clean_value = str(value).strip()
    parsed_datetime = parse_datetime(clean_value)
    if parsed_datetime is not None:
        if timezone.is_naive(parsed_datetime):
            return timezone.make_aware(parsed_datetime)
        return parsed_datetime

    return parse_date(clean_value)


def persian_date_format(date_obj):
    """Convert date to Persian format for display."""
    if not date_obj:
        return "-"
    
    try:
        if JALALI_AVAILABLE:
            # Use jdatetime for accurate conversion
            if isinstance(date_obj, datetime):
                jalali_date = jdatetime.datetime.fromgregorian(datetime=date_obj)
            else:
                jalali_date = jdatetime.date.fromgregorian(date=date_obj)
            
            persian_months = [
                'فروردین', 'اردیبهشت', 'خرداد', 'تیر', 'مرداد', 'شهریور',
                'مهر', 'آبان', 'آذر', 'دی', 'بهمن', 'اسفند'
            ]
            
            if isinstance(jalali_date, jdatetime.datetime):
                return f"{jalali_date.day} {persian_months[jalali_date.month-1]} {jalali_date.year} - {jalali_date.hour:02d}:{jalali_date.minute:02d}"
            else:
                return f"{jalali_date.day} {persian_months[jalali_date.month-1]} {jalali_date.year}"
        else:
            # Fallback: simple conversion
            persian_months = [
                'فروردین', 'اردیبهشت', 'خرداد', 'تیر', 'مرداد', 'شهریور',
                'مهر', 'آبان', 'آذر', 'دی', 'بهمن', 'اسفند'
            ]
            
            if isinstance(date_obj, datetime):
                date_obj = date_obj.date()
            
            year = date_obj.year
            month = date_obj.month
            day = date_obj.day
            
            # Simple conversion (approximate)
            persian_year = year - 621 if month > 3 else year - 622
            
            return f"{day} {persian_months[month-1]} {persian_year}"
    except Exception:
        return str(date_obj)


class PersianDatePickerWidget(forms.DateInput):
    """Widget for Persian datepicker that stores Gregorian date."""
    
    input_type = 'date'
    
    def __init__(self, attrs=None, format=None):
        if attrs is None:
            attrs = {}
        attrs['class'] = attrs.get('class', '') + ' persian-date-input'
        super().__init__(attrs, format)
    
    def render(self, name, value, attrs=None, renderer=None):
        """Render the widget with Persian datepicker."""
        
        # Get the base input
        base_input = super().render(name, value, attrs, renderer)
        
        # Add data attribute for JavaScript initialization
        if 'data-persian-datepicker' not in str(base_input):
            # The input will be handled by JavaScript
            pass
        
        return base_input


class PersianDateWidget(forms.Widget):
    """Widget for displaying dates in Persian format (read-only)."""
    
    def format_value(self, value):
        """Format the value for display."""
        if value is None:
            return ""
        return persian_date_format(value)
    
    def render(self, name, value, attrs=None, renderer=None):
        """Render the widget."""
        from django.utils.html import format_html
        from django.forms.utils import flatatt
        
        # Convert value to datetime if it's a string
        if value is not None and isinstance(value, str):
            value = _parse_aware_datetime(value)
        
        if value is None:
            value_str = ""
        else:
            value_str = persian_date_format(value)
        
        if attrs is None:
            attrs = {}
        attrs = attrs.copy()
        attrs['readonly'] = True
        attrs['style'] = 'background-color: #f8f9fa; cursor: not-allowed;'
        attrs['class'] = attrs.get('class', '') + ' persian-date-field'
        
        final_attrs = self.build_attrs(attrs, extra_attrs={'name': name})
        
        return format_html('<input type="text" value="{}"{}>', value_str, flatatt(final_attrs))


class PersianDateTimeWidget(forms.Widget):
    """Widget for displaying datetime in Persian format."""
    
    def format_value(self, value):
        """Format the value for display."""
        if value is None:
            return ""
        return persian_date_format(value)
    
    def render(self, name, value, attrs=None, renderer=None):
        """Render the widget."""
        from django.utils.html import format_html
        from django.forms.utils import flatatt
        
        # Convert value to datetime if it's a string
        if value is not None and isinstance(value, str):
            value = _parse_aware_datetime(value)
        
        if value is None:
            value_str = ""
        else:
            value_str = persian_date_format(value)
        
        if attrs is None:
            attrs = {}
        attrs = attrs.copy()
        attrs['readonly'] = True
        attrs['style'] = 'background-color: #f8f9fa; cursor: not-allowed;'
        attrs['class'] = attrs.get('class', '') + ' persian-date-field'
        
        final_attrs = self.build_attrs(attrs, extra_attrs={'name': name})
        
        return format_html('<input type="text" value="{}"{}>', value_str, flatatt(final_attrs))

