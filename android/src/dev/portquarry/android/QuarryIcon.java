package dev.portquarry.android;

import android.graphics.Canvas;
import android.graphics.ColorFilter;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.PixelFormat;
import android.graphics.Rect;
import android.graphics.drawable.Drawable;

final class QuarryIcon extends Drawable {
    enum Shape { DEVICE, FOLDER, HOME, SETTINGS, GAME }

    private final Shape shape;
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);

    QuarryIcon(Shape shape, int color) {
        this.shape = shape;
        paint.setStyle(Paint.Style.STROKE);
        paint.setStrokeCap(Paint.Cap.ROUND);
        paint.setStrokeJoin(Paint.Join.ROUND);
        paint.setStrokeWidth(1.8f);
        paint.setColor(color);
    }

    @Override public void draw(Canvas canvas) {
        Rect bounds = getBounds();
        int saved = canvas.save();
        canvas.translate(bounds.left, bounds.top);
        canvas.scale(bounds.width() / 24f, bounds.height() / 24f);
        switch (shape) {
            case DEVICE:
                canvas.drawRoundRect(6, 2.5f, 18, 21.5f, 2.7f, 2.7f, paint);
                canvas.drawLine(10, 5.5f, 14, 5.5f, paint);
                canvas.drawLine(11.4f, 18.7f, 12.6f, 18.7f, paint);
                break;
            case FOLDER:
                line(canvas, 3, 7, 3, 18, 21, 18, 21, 8, 12, 8, 9, 5, 3, 5, 3, 7);
                canvas.drawLine(3, 11, 21, 11, paint);
                break;
            case HOME:
                line(canvas, 3, 10.5f, 12, 3.5f, 21, 10.5f);
                line(canvas, 5, 9, 5, 20, 10, 20, 10, 15, 14, 15, 14, 20, 19, 20, 19, 9);
                break;
            case SETTINGS:
                slider(canvas, 5.5f, 14.5f);
                slider(canvas, 12, 9.5f);
                slider(canvas, 18.5f, 14.5f);
                break;
            case GAME:
                Path body = new Path();
                body.moveTo(8, 7);
                body.lineTo(16, 7);
                body.quadTo(20, 7, 21, 11);
                body.lineTo(22, 15.5f);
                body.quadTo(22.3f, 19, 19, 18.5f);
                body.lineTo(15.5f, 15.5f);
                body.lineTo(8.5f, 15.5f);
                body.lineTo(5, 18.5f);
                body.quadTo(1.7f, 19, 2, 15.5f);
                body.lineTo(3, 11);
                body.quadTo(4, 7, 8, 7);
                body.close();
                canvas.drawPath(body, paint);
                canvas.drawLine(6, 11.5f, 10, 11.5f, paint);
                canvas.drawLine(8, 9.5f, 8, 13.5f, paint);
                canvas.drawPoint(16, 11, paint);
                canvas.drawPoint(18, 13, paint);
                break;
        }
        canvas.restoreToCount(saved);
    }

    private void slider(Canvas canvas, float y, float knob) {
        canvas.drawLine(3, y, knob - 2.2f, y, paint);
        canvas.drawLine(knob + 2.2f, y, 21, y, paint);
        canvas.drawCircle(knob, y, 2.2f, paint);
    }

    private void line(Canvas canvas, float... points) {
        Path path = new Path();
        path.moveTo(points[0], points[1]);
        for (int index = 2; index < points.length; index += 2) {
            path.lineTo(points[index], points[index + 1]);
        }
        canvas.drawPath(path, paint);
    }

    @Override public void setAlpha(int alpha) { paint.setAlpha(alpha); invalidateSelf(); }
    @Override public void setColorFilter(ColorFilter filter) { paint.setColorFilter(filter); invalidateSelf(); }
    @Override public int getOpacity() { return PixelFormat.TRANSLUCENT; }
}
