import { ChangeDetectionStrategy, Component, inject, signal } from '@angular/core';
import { FormBuilder, ReactiveFormsModule, Validators } from '@angular/forms';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { AuthService } from '../../core/auth.service';
import { IconComponent } from '../../shared/icon.component';
import { AuthLayoutComponent } from './auth-layout.component';
import { apiErrors } from './errors';
import { PasswordInputComponent } from './password-input.component';
import { GuardedPage } from '../../core/leave.guard';

@Component({
  selector: 'app-login',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ReactiveFormsModule, RouterLink, AuthLayoutComponent, PasswordInputComponent, IconComponent],
  template: `
    <app-auth-layout>
      @if (step2FA()) {
        <div class="intro">
          <h2 class="page-title" i18n>Екі сатылы растау (2FA)</h2>
          <p class="muted" i18n>Google Authenticator қосымшасындағы 6 таңбалы кодты енгізіңіз.</p>
        </div>

        @if (error()) {
          <div class="alert" role="alert">
            <app-icon name="alert" />
            <span><b i18n>Қате!</b> {{ error() }}</span>
          </div>
        }

        <form [formGroup]="totpForm" (ngSubmit)="submit2fa()" class="form" novalidate>
          <div class="field">
            <label for="totpCode" i18n>6 таңбалы код</label>
            <input id="totpCode" class="input" type="text" inputmode="numeric" pattern="[0-9]*" maxlength="6"
                   formControlName="code" placeholder="123456" autofocus autocomplete="one-time-code"
                   style="font-size: 20px; letter-spacing: 4px; text-align: center;"
                   [attr.aria-invalid]="!!error() || null" />
          </div>
          <button type="submit" class="btn btn-primary btn-lg" [disabled]="busy() || totpForm.invalid" i18n>Растау және кіру</button>
          <button type="button" class="btn btn-ghost" (click)="cancel2fa()" [disabled]="busy()" i18n>Артқа қайту</button>
        </form>
      } @else {
        <div class="segmented" role="group" i18n-aria-label aria-label="Кіру немесе тіркелу">
          <button type="button" aria-pressed="true" i18n>Кіру</button>
          <button type="button" aria-pressed="false" routerLink="/register" i18n>Тіркелу</button>
        </div>

        <div class="intro">
          <h2 class="page-title" i18n>Қош келдіңіз!</h2>
          <p class="muted" i18n>Жалғастыру үшін аккаунтыңызға кіріңіз.</p>
        </div>

        @if (error()) {
          <div class="alert" role="alert">
            <app-icon name="alert" />
            <span><b i18n>Кіру мүмкін болмады.</b> {{ error() }}</span>
          </div>
        }
        @if (notice()) {
          <div class="alert alert-ok" role="status"><app-icon name="check" /><span>{{ notice() }}</span></div>
        }

        <form [formGroup]="form" (ngSubmit)="submit()" class="form" method="post" action="/login" novalidate>
          <div class="field">
            <label for="loginEmail" i18n>Электрондық пошта</label>
            <input id="loginEmail" class="input" type="email" name="email" formControlName="email" autocomplete="username"
                   placeholder="name@mail.kz" [attr.aria-invalid]="!!error() || null" />
          </div>
          <div class="field">
            <div class="label-row">
              <label for="loginPassword" i18n>Құпиясөз</label>
              <a routerLink="/reset" i18n>Құпиясөзді ұмыттыңыз ба?</a>
            </div>
            <app-password-input inputId="loginPassword" name="password" formControlName="password" [invalid]="!!error()" />
          </div>
          <label class="check">
            <input type="checkbox" formControlName="remember" />
            <span i18n>Мені есте сақта</span>
          </label>
          <button type="submit" class="btn btn-primary btn-lg" [disabled]="busy()" i18n>Кіру</button>
        </form>

        <p class="foot muted">
          <ng-container i18n>Аккаунтыңыз жоқ па?</ng-container>&ngsp;<a routerLink="/register" i18n>Тіркелу</a>
        </p>
      }
    </app-auth-layout>
  `,
  styleUrl: './auth.scss',
})
export class LoginComponent extends GuardedPage {
  private fb = inject(FormBuilder);
  private auth = inject(AuthService);
  private router = inject(Router);
  private route = inject(ActivatedRoute);

  protected busy = signal(false);
  private done = false;
  protected error = signal('');
  protected notice = signal(this.route.snapshot.queryParamMap.get('reset') ? $localize`Құпиясөз жаңартылды. Енді кіре аласыз.` : '');

  protected form = this.fb.nonNullable.group({
    email: ['', [Validators.required, Validators.email]],
    password: ['', Validators.required],
    remember: [true],
  });

  protected step2FA = signal(false);
  private tempToken = '';

  protected totpForm = this.fb.nonNullable.group({
    code: ['', [Validators.required, Validators.pattern(/^\s*\d{6}\s*$/)]],
  });

  cancel2fa() {
    this.step2FA.set(false);
    this.tempToken = '';
    this.totpForm.reset();
    this.error.set('');
  }

  hasUnsavedWork() {
    return !this.done && this.form.dirty && !!(this.form.value.email || this.form.value.password);
  }

  async submit() {
    this.notice.set('');
    if (this.form.invalid) {
      this.error.set($localize`Пошта мен құпиясөзді енгізіңіз.`);
      return;
    }
    this.busy.set(true);
    this.error.set('');
    const { email, password, remember } = this.form.getRawValue();
    try {
      const res = await this.auth.login(email, password, remember);
      if (res.requires_2fa && res.temp_token) {
        this.tempToken = res.temp_token;
        this.step2FA.set(true);
        this.totpForm.reset();
        return;
      }
      this.done = true;
      const next = this.route.snapshot.queryParamMap.get('next');
      await this.router.navigateByUrl(next && next.startsWith('/') && !next.startsWith('//') ? next : '/');
    } catch (e) {
      // AUTH-06: one general message, never which field is wrong.
      this.error.set(apiErrors(e).general);
    } finally {
      this.busy.set(false);
    }
  }

  async submit2fa() {
    if (this.totpForm.invalid || !this.tempToken) return;
    this.busy.set(true);
    this.error.set('');
    const code = this.totpForm.getRawValue().code.trim();
    try {
      const { email, password } = this.form.getRawValue();
      await this.auth.verify2fa(this.tempToken, code, email, password);
      this.done = true;
      const next = this.route.snapshot.queryParamMap.get('next');
      await this.router.navigateByUrl(next && next.startsWith('/') && !next.startsWith('//') ? next : '/');
    } catch (e: any) {
      const detail = e?.error?.detail || apiErrors(e).general;
      this.error.set(detail);
    } finally {
      this.busy.set(false);
    }
  }
}
