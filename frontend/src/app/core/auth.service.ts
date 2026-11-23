import { Injectable, computed, inject, signal } from '@angular/core';
import { Router } from '@angular/router';
import { firstValueFrom } from 'rxjs';
import { ApiService } from './api.service';
import { LoginResponse, Profile, User } from './models';
import { clearOfflineData } from './pwa.service';

@Injectable({ providedIn: 'root' })
export class AuthService {
  private api = inject(ApiService);
  private router = inject(Router);

  readonly user = signal<User | null>(null);
  readonly isLoggedIn = computed(() => this.user() !== null);

  /** Runs once at start-up: gets the CSRF cookie, then asks who is logged in. */
  async init(): Promise<void> {
    try {
      // Without internet there is no new CSRF cookie, but the cached profile still opens the app offline.
      await firstValueFrom(this.api.csrf()).catch(() => undefined);
      this.user.set(await firstValueFrom(this.api.me()));
    } catch {
      this.user.set(null);
    }
  }

  async login(email: string, password: string, remember: boolean): Promise<LoginResponse> {
    const res = await firstValueFrom(this.api.login(email, password, remember));
    if (res.requires_2fa) {
      return res;
    }
    this.user.set(res as User);
    await this.offerToSavePassword(email, password);
    return res;
  }

  async verify2fa(tempToken: string, code: string, email?: string, password?: string) {
    const user = await firstValueFrom(this.api.verify2fa(tempToken, code));
    this.user.set(user);
    if (email && password) {
      await this.offerToSavePassword(email, password);
    }
    return user;
  }

  async register(data: { name: string; email: string; password: string; password2: string; accept_terms: boolean }) {
    this.user.set(await firstValueFrom(this.api.register(data)));
    await this.offerToSavePassword(data.email, data.password, data.name);
  }

  /** Fetches the profile again (e.g. after the placement test changed the level). */
  async reload() {
    this.user.set(await firstValueFrom(this.api.me()));
  }

  async verifyEmail(code: string) {
    this.user.set(await firstValueFrom(this.api.verifyEmail(code)));
  }

  async updateProfile(data: Partial<Profile>) {
    this.user.set(await firstValueFrom(this.api.updateProfile(data)));
  }

  /** AUTH-13: the token cookies are removed and the learner lands on the login screen. */
  async logout(then: '/login' | '/register' = '/login') {
    try {
      await firstValueFrom(this.api.logout());
    } finally {
      await this.clear(then);
    }
  }

  /**
   * The page never reloads after login, so browsers do not always notice it. Where the Credential
   * Management API exists (Chrome, Edge), hand the login to the password manager explicitly.
   */
  private async offerToSavePassword(email: string, password: string, name?: string) {
    const PasswordCredentialCtor = (window as unknown as { PasswordCredential?: new (data: object) => Credential })
      .PasswordCredential;
    if (!PasswordCredentialCtor || !navigator.credentials?.store) return;
    try {
      await navigator.credentials.store(new PasswordCredentialCtor({ id: email, password, name: name ?? email }));
    } catch {
      /* the browser or the user declined */
    }
  }

  clear(then: '/login' | '/register' = '/login') {
    this.user.set(null);
    void clearOfflineData(); // the next person on this device must not see this learner's cached data
    return this.router.navigate([then]);
  }
}
