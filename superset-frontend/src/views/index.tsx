/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */
import 'src/public-path';

import ReactDOM from 'react-dom';
import App from './App';

// Suppress Chrome extension async response errors
// This error occurs when browser extensions inject message listeners
// that return true for async responses but the channel closes before response
// It's harmless and not from our code, so we suppress it
// Register early to catch errors that occur during page load
const suppressChromeExtensionError = (event: ErrorEvent | PromiseRejectionEvent) => {
  const errorMessage = 
    (event instanceof ErrorEvent && event.message) ||
    (event instanceof PromiseRejectionEvent && 
     event.reason && 
     typeof event.reason === 'object' && 
     'message' in event.reason && 
     typeof event.reason.message === 'string' &&
     event.reason.message) ||
    (event instanceof PromiseRejectionEvent && 
     typeof event.reason === 'string' && 
     event.reason) ||
    '';

  if (
    typeof errorMessage === 'string' &&
    (errorMessage.includes('listener indicated an asynchronous response') ||
     errorMessage.includes('message channel closed') ||
     (errorMessage.includes('asynchronous response') && errorMessage.includes('channel closed')) ||
     errorMessage.includes('A listener indicated an asynchronous response') ||
     (errorMessage.includes('returning true') && errorMessage.includes('message channel')))
  ) {
    event.preventDefault();
    if (event instanceof ErrorEvent) {
      event.stopPropagation();
    }
    // Silently ignore - this is from browser extensions, not our code
    return false;
  }
  return true;
};

// Register error handler early (before React renders)
window.addEventListener('error', suppressChromeExtensionError as EventListener, true);
window.addEventListener('unhandledrejection', suppressChromeExtensionError as EventListener, true);

// Also suppress console errors for this specific Chrome extension error
// Some extensions log errors directly to console before our handlers catch them
// Only intercept if the error matches the Chrome extension pattern
const originalConsoleError = console.error;
console.error = (...args: any[]) => {
  // Check if any argument contains the Chrome extension error message
  const hasChromeExtensionError = args.some(arg => {
    const message = 
      (typeof arg === 'string' ? arg : '') ||
      (arg && typeof arg === 'object' && 'message' in arg && typeof arg.message === 'string' ? arg.message : '') ||
      String(arg);
    
    return (
      message.includes('listener indicated an asynchronous response') ||
      message.includes('A listener indicated an asynchronous response') ||
      (message.includes('asynchronous response') && message.includes('channel closed')) ||
      (message.includes('message channel closed') && message.includes('listener')) ||
      (message.includes('returning true') && message.includes('message channel'))
    );
  });
  
  if (hasChromeExtensionError) {
    // Silently ignore Chrome extension errors - they're harmless
    return;
  }
  
  // Call original console.error for all other errors
  originalConsoleError.apply(console, args);
};

ReactDOM.render(<App />, document.getElementById('app'));
